"""
On-demand NVIDIA acceleration for Ecoa.

The installer ships without the CUDA runtime (cuBLAS + cuDNN are ~1 GB). When the
user has an NVIDIA GPU and opts in, the libraries are fetched here, straight from
the official ``nvidia-cublas-cu12`` / ``nvidia-cudnn-cu12`` wheels on PyPI, and only
their ``nvidia/*/bin/*.dll`` files are extracted into :func:`cuda_dir`.
``transcriber._register_cuda_dlls`` adds that folder to the DLL search path, so
CTranslate2 finds the libraries without any system-wide CUDA install.

Pure standard library on purpose: this module is imported at startup by the
transcriber and must stay cheap. Qt is only imported inside :func:`run_gui`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("ecoa.gpu")

#: (PyPI project, required major version). CTranslate2 4.x targets CUDA 12 + cuDNN 9.
REQUIRED_WHEELS: tuple[tuple[str, int], ...] = (
    ("nvidia-cublas-cu12", 12),
    ("nvidia-cudnn-cu12", 9),
)
PYPI_JSON = "https://pypi.org/pypi/{name}/json"
#: Only these members of a wheel are extracted: nvidia/<lib>/bin/<file>.dll
_DLL_MEMBER = re.compile(r"^nvidia/[^/]+/bin/[^/]+\.dll$", re.IGNORECASE)
_MARKER = ".complete"          # written last, so a half-finished download is never "installed"
_KEY_DLL = "cublas64_12.dll"
_CHUNK = 1 << 20
_TIMEOUT = 30                  # seconds, per network operation
_USER_AGENT = "Ecoa-gpu-setup"

#: progress_cb(fraction 0..1, human readable message)
ProgressCb = Callable[[float, str], None]


class GpuSetupError(RuntimeError):
    """Download / verification / extraction failed (message is safe to show the user)."""


@dataclass(frozen=True)
class WheelInfo:
    name: str
    version: str
    url: str
    size: int
    sha256: str


# ------------------------------------------------------------------------ detection
def has_nvidia_gpu() -> bool:
    """True if an NVIDIA GPU with a working driver looks present (Windows)."""
    if sys.platform != "win32":
        return False
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    # nvcuda.dll is installed by the NVIDIA driver (and only by it).
    if (system32 / "nvcuda.dll").exists():
        return True
    candidates = [shutil.which("nvidia-smi"), system32 / "nvidia-smi.exe",
                  Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
                  / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"]
    for exe in candidates:
        if exe and Path(exe).exists():
            try:
                out = subprocess.run([str(exe), "-L"], capture_output=True, text=True, timeout=8,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if out.returncode == 0 and "GPU" in out.stdout:
                    return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def cuda_dir() -> Path:
    """Where the downloaded CUDA DLLs live: ``%LOCALAPPDATA%\\Ecoa\\cuda``."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Ecoa" / "cuda"


def cuda_installed() -> bool:
    d = cuda_dir()
    return (d / _MARKER).exists() and (d / _KEY_DLL).exists()


# ------------------------------------------------------------------------ PyPI lookup
def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.load(resp)


def _version_key(v: str) -> tuple[int, ...]:
    """Sortable key for plain release versions like ``9.29.0.40`` (pre-releases skipped)."""
    if not re.fullmatch(r"\d+(\.\d+)*", v):
        return ()
    return tuple(int(p) for p in v.split("."))


def resolve_wheel(name: str, major: int) -> WheelInfo:
    """Newest win_amd64 wheel of ``name`` whose major version is ``major``."""
    try:
        data = _get_json(PYPI_JSON.format(name=name))
    except OSError as exc:
        raise GpuSetupError(f"Não foi possível consultar o PyPI ({exc}).") from exc
    best: tuple[tuple[int, ...], dict, str] | None = None
    for version, files in data.get("releases", {}).items():
        key = _version_key(version)
        if not key or key[0] != major:
            continue
        for f in files:
            if (f.get("packagetype") == "bdist_wheel" and not f.get("yanked")
                    and f.get("filename", "").endswith("win_amd64.whl")):
                if best is None or key > best[0]:
                    best = (key, f, version)
    if best is None:
        raise GpuSetupError(f"Nenhum pacote {name} {major}.x para Windows foi encontrado no PyPI.")
    _, f, version = best
    return WheelInfo(name=name, version=version, url=f["url"], size=int(f.get("size", 0)),
                     sha256=f["digests"]["sha256"])


def resolve_all() -> list[WheelInfo]:
    return [resolve_wheel(name, major) for name, major in REQUIRED_WHEELS]


# ------------------------------------------------------------------------ download
def _download(wheel: WheelInfo, dest: Path, on_bytes: Callable[[int], None]) -> None:
    """Stream ``wheel`` to ``dest`` and verify its sha256."""
    req = urllib.request.Request(wheel.url, headers={"User-Agent": _USER_AGENT})
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp, open(dest, "wb") as out:
            while chunk := resp.read(_CHUNK):
                out.write(chunk)
                digest.update(chunk)
                on_bytes(len(chunk))
    except OSError as exc:
        raise GpuSetupError(f"Falha ao baixar {wheel.name}: {exc}") from exc
    if digest.hexdigest() != wheel.sha256:
        raise GpuSetupError(f"Verificação de integridade (SHA-256) falhou para {wheel.name}.")


def _extract_dlls(wheel_path: Path, target: Path) -> int:
    """Extract ``nvidia/*/bin/*.dll`` flat into ``target``; returns the file count."""
    count = 0
    with zipfile.ZipFile(wheel_path) as zf:
        for member in zf.namelist():
            if _DLL_MEMBER.match(member):
                with zf.open(member) as src, open(target / Path(member).name, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                count += 1
    return count


def download_cuda(progress_cb: ProgressCb | None = None, dry_run: bool = False) -> list[WheelInfo]:
    """Download and install the CUDA runtime DLLs into :func:`cuda_dir`.

    With ``dry_run`` only the PyPI URLs / sizes are resolved (nothing is downloaded).
    Returns the wheels involved. Raises :class:`GpuSetupError` on any failure; the
    previous installation (if any) is only replaced once everything succeeded.
    """
    report = progress_cb or (lambda _f, _m: None)
    report(0.0, "Consultando o PyPI…")
    wheels = resolve_all()
    for w in wheels:
        log.info("resolved %s %s (%.0f MB) %s", w.name, w.version, w.size / 1e6, w.url)
    if dry_run:
        return wheels

    total = sum(w.size for w in wheels) or 1
    done = 0
    target = cuda_dir()
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="cuda-", dir=target.parent))
    try:
        for w in wheels:
            wheel_file = staging / f"{w.name}.whl"

            def on_bytes(n: int, _w: WheelInfo = w) -> None:
                nonlocal done
                done += n
                report(min(done / total, 0.99), f"Baixando {_w.name} {_w.version}… "
                                                f"{done / 1e6:.0f} de {total / 1e6:.0f} MB")

            _download(w, wheel_file, on_bytes)
            report(min(done / total, 0.99), f"Extraindo {w.name}…")
            if _extract_dlls(wheel_file, staging) == 0:
                raise GpuSetupError(f"O pacote {w.name} não contém DLLs esperadas.")
            wheel_file.unlink()
        if not (staging / _KEY_DLL).exists():
            raise GpuSetupError(f"{_KEY_DLL} não encontrado após a extração.")
        (staging / _MARKER).write_text("\n".join(f"{w.name}=={w.version}" for w in wheels),
                                       encoding="utf-8")
        shutil.rmtree(target, ignore_errors=True)
        staging.replace(target)          # atomic swap on the same volume
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    report(1.0, "Aceleração NVIDIA instalada.")
    log.info("CUDA libraries installed in %s", target)
    return wheels


# ------------------------------------------------------------------------ GUI (--setup-gpu)
_DIALOG_QSS = """
QDialog { background: #0B1020; }
QLabel { color: #E6EAF5; font-size: 13px; }
QLabel#title { font-size: 16px; font-weight: 600; }
QProgressBar { background: #151B30; border: none; border-radius: 4px; height: 8px; }
QProgressBar::chunk { border-radius: 4px;
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #22D3EE, stop:1 #A855F7); }
QPushButton { background: #1B2340; color: #E6EAF5; border: none; border-radius: 6px; padding: 7px 18px; }
QPushButton:hover { background: #26305A; }
"""


def run_gui(dry_run: bool = False) -> int:
    """Small progress dialog around :func:`download_cuda`. Returns a process exit code."""
    import threading

    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QApplication, QDialog, QLabel, QProgressBar, QPushButton,
                                 QVBoxLayout)

    class _Signals(QObject):
        progress = pyqtSignal(float, str)
        finished = pyqtSignal(str)          # "" on success, else the error message

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Ecoa")
    dlg = QDialog()
    dlg.setWindowTitle("Ecoa — Aceleração NVIDIA")
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    dlg.setMinimumWidth(440)
    dlg.setStyleSheet(_DIALOG_QSS)
    title = QLabel("Baixando a aceleração para placas NVIDIA")
    title.setObjectName("title")
    status = QLabel("Preparando…")
    bar = QProgressBar()
    bar.setRange(0, 1000)
    bar.setTextVisible(False)
    close = QPushButton("Fechar")
    close.setEnabled(False)
    close.clicked.connect(dlg.accept)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(24, 22, 24, 20)
    lay.setSpacing(12)
    for w in (title, status, bar, close):
        lay.addWidget(w)
    lay.setAlignment(close, Qt.AlignmentFlag.AlignRight)

    sig = _Signals()
    result = {"error": ""}

    def on_progress(fraction: float, message: str) -> None:
        bar.setValue(int(fraction * 1000))
        status.setText(message)

    def on_finished(error: str) -> None:
        result["error"] = error
        close.setEnabled(True)
        if error:
            status.setText(f"Não foi possível concluir: {error}\n"
                           "O Ecoa continuará usando o processador (CPU).")
        else:
            bar.setValue(1000)
            status.setText("Pronto! A aceleração será usada na próxima vez que o Ecoa abrir.")
            QTimer.singleShot(1500, dlg.accept)      # let the user read the confirmation

    sig.progress.connect(on_progress)
    sig.finished.connect(on_finished)

    def work() -> None:
        try:
            download_cuda(lambda f, m: sig.progress.emit(f, m), dry_run=dry_run)
            sig.finished.emit("")
        except Exception as exc:  # noqa: BLE001 - any failure is reported to the user
            log.exception("GPU setup failed")
            sig.finished.emit(str(exc))

    threading.Thread(target=work, name="gpu-setup", daemon=True).start()
    dlg.exec()
    return 1 if result["error"] else 0
