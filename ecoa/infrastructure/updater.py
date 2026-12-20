"""
Update check for the installed (frozen) Ecoa build.

Privacy: the only request is ``GET https://api.github.com/repos/Vinizeira/ecoa/releases/latest``
(no auth, no identifiers beyond the HTTP User-Agent ``Ecoa-updater``). Nothing about the user,
their audio or their text is sent. The installer is downloaded only when the user clicks
"Baixar e instalar".

Flow::

    check_for_update()  ->  UpdateInfo | None        (background thread, never raises)
    download_update()   ->  Path to a verified installer (sha256 digest from the API, else size)
    launch_installer()  ->  starts Inno Setup silently; the caller then quits Ecoa

This module has no Qt dependency; :mod:`ecoa.ui.updates` wires it to the UI.
The HTTP layer is injectable (``http=``) so tests never touch the network.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol
from urllib.parse import urlsplit

from ecoa import __version__

log = logging.getLogger(__name__)

REPO = "Vinizeira/ecoa"   # public source repo; installers are attached to its releases
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
LIST_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
RELEASES_URL = f"https://github.com/{REPO}/releases"
USER_AGENT = "Ecoa-updater"
TIMEOUT_S = 5.0
DOWNLOAD_TIMEOUT_S = 30.0          # per socket operation, not for the whole file
MAX_INSTALLER_BYTES = 1_000_000_000

#: hosts the installer (and the API redirects) may come from; HTTPS only
ALLOWED_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})

#: Inno Setup flags for an in-place upgrade. ``/ECOAUPDATE`` is read by packaging/ecoa.iss: it
#: waits for this Ecoa to exit, skips the optional GPU download and relaunches Ecoa when done.
#: (Relaunch is that [Run] entry, not /RESTARTAPPLICATIONS: Ecoa does not register with the
#: Restart Manager, so Inno could not restart it that way.)
INSTALLER_FLAGS = ("/SILENT", "/SP-", "/NOCANCEL", "/SUPPRESSMSGBOXES", "/NORESTART",
                   "/CLOSEAPPLICATIONS", "/ECOAUPDATE")


class UpdateError(Exception):
    """User-facing failure while downloading or verifying an update."""


# =========================================================================== HTTP layer
class Http(Protocol):
    def get_json(self, url: str, timeout: float) -> Any: ...

    def stream(self, url: str, timeout: float) -> tuple[int | None, Iterator[bytes]]: ...


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to HTTPS hosts on the allowlist."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if not is_allowed_url(newurl):
            raise urllib.error.URLError(f"redirect to a disallowed URL: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UrllibHttp:
    """Standard-library HTTP client (HTTPS + allowlisted hosts only, including redirects)."""

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_SafeRedirect())

    def _open(self, url: str, timeout: float, accept: str) -> Any:
        if not is_allowed_url(url):
            raise UpdateError(f"URL não permitida: {url}")
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        return self._opener.open(req, timeout=timeout)

    def get_json(self, url: str, timeout: float) -> Any:
        with self._open(url, timeout, "application/vnd.github+json") as resp:
            return json.loads(resp.read(2_000_000).decode("utf-8"))

    def stream(self, url: str, timeout: float) -> tuple[int | None, Iterator[bytes]]:
        resp = self._open(url, timeout, "application/octet-stream")
        if not is_allowed_url(resp.geturl()):           # final URL after redirects
            resp.close()
            raise UpdateError("download redirecionado para um endereço não permitido")
        length = resp.headers.get("Content-Length")
        total = int(length) if length and length.isdigit() else None

        def chunks() -> Iterator[bytes]:
            with resp:
                while True:
                    block = resp.read(256 * 1024)
                    if not block:
                        return
                    yield block

        return total, chunks()


# =========================================================================== helpers
def is_allowed_url(url: str) -> bool:
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return False
    return parts.scheme == "https" and (parts.hostname or "").lower() in ALLOWED_HOSTS \
        and parts.port in (None, 443)


def parse_version(text: str) -> tuple[int, ...] | None:
    """``"v0.1.4"`` -> ``(0, 1, 4)``; None for anything that is not a plain release version."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", str(text or "").strip())
    if not m:
        return None
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:   # 0.2 == 0.2.0
        parts.pop()
    return tuple(parts)


def is_newer(candidate: str, current: str) -> bool:
    try:
        from packaging.version import InvalidVersion, Version
        try:
            a, b = Version(str(candidate).lstrip("v")), Version(str(current).lstrip("v"))
            return not a.is_prerelease and a > b
        except InvalidVersion:
            pass
    except ImportError:                       # the frozen build does not ship packaging
        pass
    a_t, b_t = parse_version(candidate), parse_version(current)
    return a_t is not None and b_t is not None and a_t > b_t


def asset_name(version: str) -> str:
    return f"Ecoa-Setup-{version}.exe"


def updates_supported() -> bool:
    """Installed (frozen) build, or a source run with ``ECOA_UPDATE_CHECK=1`` for testing."""
    env = os.environ.get("ECOA_UPDATE_CHECK", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    return bool(getattr(sys, "frozen", False)) or env in ("1", "true", "yes", "on")


# =========================================================================== check
@dataclass(frozen=True)
class UpdateInfo:
    version: str                # "0.1.4"
    tag: str                    # "v0.1.4"
    page_url: str               # release page ("Ver novidades")
    notes: str
    asset_name: str
    asset_url: str
    size: int
    sha256: str | None          # hex digest from the API, when GitHub provides it


def select_asset(release: dict, version: str) -> dict | None:
    want = asset_name(version)
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == want:
            return asset
    return None


def _digest(asset: dict) -> str | None:
    raw = str(asset.get("digest") or "")
    if raw.lower().startswith("sha256:"):
        hexd = raw.split(":", 1)[1].strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", hexd):
            return hexd
    return None


def _release_info(release: Any) -> UpdateInfo | None:
    """UpdateInfo for any published, usable release (newer or not)."""
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    tag = str(release.get("tag_name") or "")
    version = tag.lstrip("vV")
    if parse_version(version) is None:
        return None
    asset = select_asset(release, version)
    if asset is None:
        log.info("release %s has no %s asset; ignoring", version, asset_name(version))
        return None
    url = str(asset.get("browser_download_url") or "")
    size = asset.get("size")
    if not is_allowed_url(url) or not isinstance(size, int) or not 0 < size <= MAX_INSTALLER_BYTES:
        log.warning("release %s: unusable asset (url=%r size=%r)", version, url, size)
        return None
    page = str(release.get("html_url") or "")
    return UpdateInfo(version=version, tag=tag,
                      page_url=page if is_allowed_url(page) else f"{RELEASES_URL}/tag/{tag}",
                      notes=str(release.get("body") or ""), asset_name=asset_name(version),
                      asset_url=url, size=size, sha256=_digest(asset))


def parse_release(release: Any, current: str = __version__) -> UpdateInfo | None:
    """UpdateInfo when ``release`` (GitHub API JSON) is a newer, usable release."""
    info = _release_info(release)
    return info if info is not None and is_newer(info.version, current) else None


def list_releases(*, http: Http | None = None) -> list[UpdateInfo]:
    """Published releases with an installer, newest first. Raises UpdateError on any failure.

    Network only when called (the "Mostrar versões anteriores" button).
    """
    try:
        data = (http or UrllibHttp()).get_json(LIST_URL, TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - offline / 403 rate limit / DNS / bad JSON
        log.info("release list failed: %s", exc)
        raise UpdateError("Não foi possível carregar as versões") from exc
    if not isinstance(data, list):
        raise UpdateError("Resposta inesperada do GitHub")
    infos = [i for i in map(_release_info, data) if i is not None]
    infos.sort(key=lambda i: parse_version(i.version) or (), reverse=True)
    return infos


def check_for_update(current: str = __version__, *, http: Http | None = None,
                     skipped: str = "", raise_errors: bool = False) -> UpdateInfo | None:
    """Newest release if it is newer than ``current`` and not ``skipped``; None otherwise.

    Offline, rate-limited or malformed answers are logged and return None (``raise_errors``
    re-raises them as UpdateError, for the manual "Verificar atualizações" button).
    """
    try:
        data = (http or UrllibHttp()).get_json(API_URL, TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - offline / 403 rate limit / DNS / bad JSON
        log.info("update check failed: %s", exc)
        if raise_errors:
            raise UpdateError("Não foi possível verificar atualizações") from exc
        return None
    info = parse_release(data, current)
    if info is None:
        log.info("update check: Ecoa %s is up to date", current)
        return None
    if skipped and info.version == skipped:
        log.info("update check: %s available but skipped by the user", info.version)
        return None
    log.info("update check: %s available (running %s)", info.version, current)
    return info


# =========================================================================== download
def download_dir() -> Path:
    return Path(tempfile.gettempdir()) / "Ecoa-update"


def download_update(info: UpdateInfo, *, http: Http | None = None, dest_dir: Path | None = None,
                    progress: Callable[[float], None] | None = None,
                    cancelled: Callable[[], bool] | None = None) -> Path:
    """Download the installer and verify it. Returns the verified path or raises UpdateError.

    The file is written as ``*.part`` and only renamed once its size and sha256 (when the API
    gave one) match, so an unverified installer never sits under its final name.
    """
    if not is_allowed_url(info.asset_url):
        raise UpdateError("Endereço de download não permitido")
    dest_dir = Path(dest_dir) if dest_dir is not None else download_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / info.asset_name
    part = final.with_name(final.name + ".part")
    h = hashlib.sha256()
    done = 0
    try:
        _total, chunks = (http or UrllibHttp()).stream(info.asset_url, DOWNLOAD_TIMEOUT_S)
        with open(part, "wb") as fh:
            for block in chunks:
                if cancelled is not None and cancelled():
                    raise UpdateError("Download cancelado")
                done += len(block)
                if done > info.size:
                    raise UpdateError("O arquivo baixado é maior que o esperado")
                h.update(block)
                fh.write(block)
                if progress is not None:
                    progress(min(1.0, done / info.size))
        if done != info.size:
            raise UpdateError("Download incompleto")
        if info.sha256 is not None and h.hexdigest() != info.sha256:
            raise UpdateError("A verificação de integridade falhou (sha256 diferente)")
        os.replace(part, final)
    except UpdateError:
        _unlink(part)
        raise
    except Exception as exc:  # noqa: BLE001 - network / disk errors
        _unlink(part)
        log.warning("update download failed: %s", exc)
        raise UpdateError("Não foi possível baixar a atualização") from exc
    log.info("update %s downloaded and verified (%s, %d bytes, sha256=%s)", info.version, final,
             done, h.hexdigest() if info.sha256 else "n/a (size only)")
    return final


def verify_file(path: Path, info: UpdateInfo) -> bool:
    """Re-check a downloaded installer right before running it."""
    try:
        path = Path(path)
        if path.stat().st_size != info.size:
            return False
        if info.sha256 is None:
            return True
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest() == info.sha256
    except OSError:
        return False


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# =========================================================================== install
def _installed_for_all_users() -> bool:
    """The running Ecoa lives under Program Files (an "all users" install)."""
    exe = Path(sys.executable).resolve()
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        root = os.environ.get(var)
        if root:
            try:
                exe.relative_to(Path(root).resolve())
                return True
            except ValueError:
                continue
    return False


def installer_command(path: Path) -> list[str]:
    scope = "/ALLUSERS" if _installed_for_all_users() else "/CURRENTUSER"
    log_file = Path(path).with_suffix(".log")
    return [str(path), *INSTALLER_FLAGS, scope, f"/LOG={log_file}"]


def launch_installer(path: Path, info: UpdateInfo, *,
                     popen: Callable[..., Any] = subprocess.Popen) -> None:
    """Start the verified installer detached from Ecoa. The caller must quit Ecoa next."""
    if not verify_file(Path(path), info):
        raise UpdateError("O instalador não passou na verificação; baixe de novo")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    cmd = installer_command(Path(path))
    log.info("launching installer: %s", " ".join(cmd))
    popen(cmd, close_fds=True, creationflags=flags)
