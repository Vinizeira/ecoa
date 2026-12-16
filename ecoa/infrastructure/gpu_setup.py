"""
On-demand NVIDIA acceleration for Ecoa.

The installer ships without the CUDA runtime (the cuBLAS + cuDNN wheels total ~1.2 GB).
When the user has an NVIDIA GPU and opts in, only the three required DLLs are fetched
from the official ``nvidia-cublas-cu12`` / ``nvidia-cudnn-cu12`` wheels on PyPI and
extracted into :func:`cuda_dir`.
``transcriber._register_cuda_dlls`` adds that folder to the DLL search path, so
CTranslate2 finds the libraries without any system-wide CUDA install.

Pure standard library on purpose: this module is imported at startup by the
transcriber and must stay cheap. Qt is only imported inside :func:`run_gui`.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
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
from dataclasses import dataclass, replace
from pathlib import Path

log = logging.getLogger("ecoa.gpu")

#: (PyPI project, required major version). CTranslate2 4.x targets CUDA 12 + cuDNN 9.
REQUIRED_WHEELS: tuple[tuple[str, int], ...] = (
    ("nvidia-cublas-cu12", 12),
    ("nvidia-cudnn-cu12", 9),
)
PYPI_JSON = "https://pypi.org/pypi/{name}/json"
#: Only these members of a wheel are extracted: nvidia/<lib>/bin/<file>.dll
_MARKER = ".complete"          # written last, so a half-finished download is never "installed"
_KEY_DLL = "cublas64_12.dll"
_CHUNK = 1 << 20
_RANGE_BLOCK = 4 << 20
_TIMEOUT = 30                  # seconds, per network operation
_USER_AGENT = "Ecoa-gpu-setup"
# Rounded estimate for the three compressed DLLs plus HTTP range overhead.
CUDA_DOWNLOAD_ESTIMATE_BYTES = 570_000_000
CUDA_DOWNLOAD_ESTIMATE_LABEL = f"~{CUDA_DOWNLOAD_ESTIMATE_BYTES / 1e6:.0f} MB"

_REQUIRED_DLLS = {
    "nvidia-cublas-cu12": (
        "nvidia/cublas/bin/cublas64_12.dll",
        "nvidia/cublas/bin/cublasLt64_12.dll",
    ),
    "nvidia-cudnn-cu12": ("nvidia/cudnn/bin/cudnn64_9.dll",),
}
#: progress_cb(fraction 0..1, human readable message)
ProgressCb = Callable[[float, str], None]


class GpuSetupError(RuntimeError):
    """Download / verification / extraction failed (message is safe to show the user)."""


class _RangeUnsupported(GpuSetupError):
    """The host ignored or rejected HTTP Range requests."""


@dataclass(frozen=True)
class WheelInfo:
    name: str
    version: str
    url: str
    size: int
    sha256: str
    selected_size: int = 0


class _RangeReader:
    """Seekable read-only HTTP view of a wheel, fetching only needed byte ranges."""

    def __init__(self, url: str, size: int) -> None:
        self.url = url
        self.size = size
        self.position = 0
        self._cache_start = -1
        self._cache = b""
        self.bytes_fetched = 0
        self.on_bytes: Callable[[int], None] | None = None
        self._closed = False

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if self._closed:
            raise ValueError("I/O operation on closed wheel reader")
        if whence == os.SEEK_CUR:
            offset += self.position
        elif whence == os.SEEK_END:
            offset += self.size
        elif whence != os.SEEK_SET:
            raise ValueError(f"invalid whence ({whence}, should be 0, 1 or 2)")
        if offset < 0:
            raise ValueError("negative seek position")
        self.position = offset
        return offset

    def tell(self) -> int:
        return self.position

    def readable(self) -> bool:
        return not self._closed

    def seekable(self) -> bool:
        return not self._closed

    def read(self, size: int = -1) -> bytes:
        if self._closed:
            raise ValueError("I/O operation on closed wheel reader")
        if size is None or size < 0:
            size = max(0, self.size - self.position)
        end = min(self.position + size, self.size)
        chunks: list[bytes] = []
        while self.position < end:
            cached_end = self._cache_start + len(self._cache)
            if not (self._cache_start <= self.position < cached_end):
                self._fetch()
                cached_end = self._cache_start + len(self._cache)
            offset = self.position - self._cache_start
            count = min(end - self.position, cached_end - self.position)
            chunks.append(self._cache[offset:offset + count])
            self.position += count
        return b"".join(chunks)

    def _fetch(self) -> None:
        start = self.position
        end = min(start + _RANGE_BLOCK, self.size) - 1
        req = urllib.request.Request(
            self.url,
            headers={"Range": f"bytes={start}-{end}", "User-Agent": _USER_AGENT},
        )
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as response:
                status = getattr(response, "status", None) or response.getcode()
                if status != 206:
                    raise _RangeUnsupported(
                        "O servidor não aceita download parcial; será usado o wheel completo.")
                content_range = response.headers.get("Content-Range", "")
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                expected_length = end - start + 1
                content_length = response.headers.get("Content-Length")
                if (match is None or content_length is None
                        or int(match.group(1)) != start or int(match.group(2)) != end
                        or int(match.group(3)) != self.size
                        or int(content_length) != expected_length):
                    raise GpuSetupError("Resposta de intervalo inválida ao ler o wheel.")
                data = response.read(expected_length + 1)
        except (OSError, TimeoutError) as exc:
            raise GpuSetupError(f"Falha ao ler o wheel {self.url}: {exc}") from exc
        if len(data) != expected_length:
            raise GpuSetupError("Tamanho inesperado na resposta parcial do wheel.")
        self._cache_start, self._cache = start, data
        self.bytes_fetched += len(data)
        if self.on_bytes is not None:
            self.on_bytes(len(data))

    def close(self) -> None:
        self._closed = True
        self._cache = b""


@dataclass
class _PreparedWheel:
    wheel: WheelInfo
    reader: _RangeReader | None
    archive: zipfile.ZipFile
    members: tuple[tuple[zipfile.ZipInfo, bytes], ...]
    selected_size: int

    def close(self) -> None:
        self.archive.close()
        if self.reader is not None:
            self.reader.close()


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


def _wheel_members(
    wheel: WheelInfo, archive: zipfile.ZipFile,
) -> tuple[tuple[zipfile.ZipInfo, bytes], ...]:
    required = _REQUIRED_DLLS.get(wheel.name)
    if required is None:
        raise GpuSetupError(f"Pacote NVIDIA não reconhecido: {wheel.name}.")

    record_prefix = wheel.name.replace("-", "_") + "-"
    record_names = [name for name in archive.namelist()
                    if name.startswith(record_prefix) and name.endswith(".dist-info/RECORD")]
    if len(record_names) != 1:
        raise GpuSetupError(f"RECORD ausente ou ambíguo no pacote {wheel.name}.")

    expected: dict[str, tuple[bytes, int]] = {}
    with archive.open(record_names[0]) as record_file:
        rows = csv.reader(io.StringIO(record_file.read().decode("utf-8")))
        for row in rows:
            if not row or row[0] not in required:
                continue
            if len(row) != 3 or not row[1].startswith("sha256="):
                raise GpuSetupError(f"Hash inválido no RECORD de {wheel.name}.")
            encoded = row[1][len("sha256="):]
            try:
                digest = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
                size = int(row[2])
            except (ValueError, base64.binascii.Error) as exc:
                raise GpuSetupError(f"RECORD inválido no pacote {wheel.name}.") from exc
            expected[row[0]] = (digest, size)

    members = []
    for member in required:
        try:
            info = archive.getinfo(member)
            digest, size = expected[member]
        except KeyError as exc:
            raise GpuSetupError(f"{member} ausente do pacote {wheel.name}.") from exc
        if size != info.file_size or len(digest) != hashlib.sha256().digest_size:
            raise GpuSetupError(f"Metadados de integridade inválidos para {member}.")
        members.append((info, digest))
    return tuple(members)


def _prepare_wheel(wheel: WheelInfo) -> _PreparedWheel:
    reader = _RangeReader(wheel.url, wheel.size)
    archive = None
    try:
        archive = zipfile.ZipFile(reader)
        members = _wheel_members(wheel, archive)
        selected_size = (sum(info.compress_size for info, _ in members)
                         + reader.bytes_fetched + len(members) * _RANGE_BLOCK)
        return _PreparedWheel(wheel, reader, archive, members, selected_size)
    except BaseException:
        if archive is not None:
            archive.close()
        reader.close()
        raise


def _extract_members(
    archive: zipfile.ZipFile,
    members: tuple[tuple[zipfile.ZipInfo, bytes], ...],
    target: Path,
) -> None:
    for info, expected_digest in members:
        destination = target / Path(info.filename).name
        digest = hashlib.sha256()
        size = 0
        with archive.open(info) as src, destination.open("wb") as dst:
            while chunk := src.read(_CHUNK):
                dst.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        if size != info.file_size or digest.digest() != expected_digest:
            destination.unlink(missing_ok=True)
            raise GpuSetupError(f"Verificação de integridade falhou para {info.filename}.")


def download_cuda(progress_cb: ProgressCb | None = None, dry_run: bool = False) -> list[WheelInfo]:
    """Download and install the CUDA runtime DLLs into :func:`cuda_dir`.

    With ``dry_run`` the PyPI metadata and wheel indexes are read by HTTP range; DLL
    contents are not downloaded. Hosts without range support fall back to full wheels.
    Returns the wheels involved. Raises :class:`GpuSetupError` on any failure; the
    previous installation (if any) is only replaced once everything succeeded.
    """
    report = progress_cb or (lambda _f, _m: None)
    report(0.0, "Consultando o PyPI…")
    wheels = resolve_all()
    prepared: dict[str, _PreparedWheel] = {}
    staging: Path | None = None
    try:
        selected_sizes: dict[str, int] = {}
        for wheel in wheels:
            try:
                item = _prepare_wheel(wheel)
            except _RangeUnsupported:
                selected_sizes[wheel.name] = wheel.size
                log.warning("%s does not support HTTP ranges; using the full wheel", wheel.name)
            else:
                prepared[wheel.name] = item
                selected_sizes[wheel.name] = item.selected_size

        result = [replace(wheel, selected_size=selected_sizes[wheel.name]) for wheel in wheels]
        for wheel in result:
            log.info("resolved %s %s (%.0f MB to download; wheel %.0f MB) %s",
                     wheel.name, wheel.version, wheel.selected_size / 1e6, wheel.size / 1e6,
                     wheel.url)
        if dry_run:
            return result

        total = sum(wheel.selected_size for wheel in result) or 1
        downloaded = [sum(item.reader.bytes_fetched for item in prepared.values()
                          if item.reader is not None)]

        def on_bytes(count: int, description: str) -> None:
            downloaded[0] += count
            report(min(downloaded[0] / total, 0.99),
                   f"{description} {downloaded[0] / 1e6:.0f} de {total / 1e6:.0f} MB")

        target = cuda_dir()
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="cuda-", dir=target.parent))
        for wheel in wheels:
            item = prepared.get(wheel.name)
            if item is not None:
                if item.reader is not None:
                    item.reader.on_bytes = lambda n, name=wheel.name: on_bytes(
                        n, f"Baixando e verificando {name}…")
                _extract_members(item.archive, item.members, staging)
            else:
                wheel_file = staging / f"{wheel.name}.whl"

                def on_full_wheel_bytes(count: int, name: str = wheel.name) -> None:
                    on_bytes(count, f"Baixando {name}…")

                _download(wheel, wheel_file, on_full_wheel_bytes)
                with zipfile.ZipFile(wheel_file) as archive:
                    _extract_members(archive, _wheel_members(wheel, archive), staging)
                wheel_file.unlink()

            report(min(downloaded[0] / total, 0.99), f"Validando {wheel.name}…")

        if not (staging / _KEY_DLL).exists():
            raise GpuSetupError(f"{_KEY_DLL} não encontrado após a extração.")
        (staging / _MARKER).write_text("\n".join(f"{w.name}=={w.version}" for w in wheels),
                                       encoding="utf-8")
        shutil.rmtree(target, ignore_errors=True)
        staging.replace(target)          # atomic swap on the same volume
        staging = None
        report(1.0, "Aceleração NVIDIA instalada.")
        log.info("CUDA libraries installed in %s", target)
        return result
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        for item in prepared.values():
            item.close()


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
