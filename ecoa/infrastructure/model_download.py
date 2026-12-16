"""
Resumable, verified downloads of catalogue models (stdlib only: urllib + hashlib).

* each file is fetched into ``<name>.part`` and resumed with an HTTP ``Range`` request when a
  partial file exists (a cancelled or interrupted download continues where it stopped);
* the finished file must have the exact byte size from the catalogue, and weight files must
  match their SHA-256 (Hugging Face LFS oid) - a mismatch deletes the file and fails;
* progress is reported as (fraction 0..1, message) for the whole model; ``cancel`` is a
  :class:`threading.Event` checked between 1 MiB chunks.

Run it on a worker thread; :func:`download_model` blocks until done.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from ecoa.infrastructure.model_catalog import ModelFile, ModelSpec, model_path

log = logging.getLogger(__name__)

CHUNK = 1 << 20
TIMEOUT_S = 30
USER_AGENT = "Ecoa-model-downloader/1.0"

Progress = Callable[[float, str], None]


class DownloadCancelled(Exception):
    pass


def _sha256(path: Path, cancel: threading.Event | None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            block = fh.read(CHUNK * 4)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _verify(path: Path, f: ModelFile, cancel: threading.Event | None) -> None:
    size = path.stat().st_size
    if size != f.size:
        raise OSError(f"{f.name}: tamanho {size} ≠ {f.size} bytes")
    if f.sha256:
        digest = _sha256(path, cancel)
        if digest != f.sha256:
            raise OSError(f"{f.name}: soma SHA-256 não confere (arquivo corrompido)")


def _fetch(url: str, part: Path, f: ModelFile, done_before: int, total: int,
           progress: Progress | None, cancel: threading.Event | None) -> None:
    have = part.stat().st_size if part.exists() else 0
    if have > f.size:                           # stale / wrong partial file
        part.unlink()
        have = 0
    if have == f.size:
        return
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if have:
        req.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        status = getattr(resp, "status", 200)
        mode = "ab"
        if have and status != 206:              # server ignored the Range: start over
            have, mode = 0, "wb"
        last = 0.0
        with part.open(mode) as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled()
                block = resp.read(CHUNK)
                if not block:
                    break
                out.write(block)
                have += len(block)
                now = time.monotonic()
                if progress is not None and now - last > 0.2:
                    last = now
                    progress(min(0.999, (done_before + have) / max(total, 1)),
                             f"Baixando {f.name} — {(done_before + have) / 1e6:.0f} de "
                             f"{total / 1e6:.0f} MB")
    if have != f.size:
        raise OSError(f"{f.name}: download incompleto ({have} de {f.size} bytes)")


def download_model(spec: ModelSpec, progress: Progress | None = None,
                   cancel: threading.Event | None = None, retries: int = 3) -> Path:
    """Download (or finish downloading) ``spec`` into ``models/<id>``. Returns the folder.

    Raises:
        DownloadCancelled: ``cancel`` was set (partial files are kept for resuming).
        OSError: network failure after ``retries`` attempts, or a verification error.
    """
    root = model_path(spec)
    root.mkdir(parents=True, exist_ok=True)
    total = spec.size_bytes
    done = 0
    for f in spec.files:
        final = root / f.name
        if final.is_file() and final.stat().st_size == f.size:
            done += f.size
            continue
        part = root / (f.name + ".part")
        attempt = 0
        while True:
            try:
                _fetch(spec.url(f), part, f, done, total, progress, cancel)
                break
            except DownloadCancelled:
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                attempt += 1
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 416:
                    part.unlink(missing_ok=True)       # range not satisfiable: restart file
                if attempt > retries:
                    raise OSError(f"Falha ao baixar {f.name}: {exc}") from exc
                log.warning("download of %s failed (%s); retry %d/%d", f.name, exc, attempt, retries)
                if cancel is not None and cancel.wait(min(2 ** attempt, 10)):
                    raise DownloadCancelled() from None
        if progress is not None:
            progress(min(0.999, (done + f.size) / total), f"Verificando {f.name}…")
        try:
            _verify(part, f, cancel)
        except DownloadCancelled:
            raise
        except OSError:
            part.unlink(missing_ok=True)
            raise
        os.replace(part, final)
        done += f.size
    if progress is not None:
        progress(1.0, "Pronto")
    log.info("model %s downloaded (%s)", spec.id, spec.size_label)
    return root
