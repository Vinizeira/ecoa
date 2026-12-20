"""Device resolution for device="auto" and the NVIDIA hint card.

Fakes only: no GPU, no CUDA DLLs, no registry (QSettings goes to a temp INI), offscreen Qt.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ecoa.infrastructure import transcriber as tr  # noqa: E402
from ecoa.config import ModelConfig  # noqa: E402


class _FakeCT2:
    def __init__(self, gpus: int) -> None:
        self.gpus = gpus

    def get_cuda_device_count(self) -> int:
        return self.gpus

    def get_supported_compute_types(self, _device: str):
        return ["float16", "int8_float16", "int8", "float32"]


def _resolve(monkeypatch, *, device="auto", gpus=1, loadable=False, vram=8188):
    monkeypatch.setattr(tr, "ctranslate2", _FakeCT2(gpus))
    monkeypatch.setattr(tr, "cuda_runtime_loadable", lambda: loadable)
    monkeypatch.setattr(tr, "_cuda_vram_mib", lambda: vram)
    t = tr.Transcriber(ModelConfig(device=device))
    return t._resolve_device()


def test_auto_without_cuda_dlls_picks_cpu_int8(monkeypatch, caplog):
    with caplog.at_level("INFO", logger=tr.logger.name):
        assert _resolve(monkeypatch, loadable=False) == ("cpu", "int8")
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


def test_auto_with_dlls_and_probe_ok_picks_cuda(monkeypatch):
    device, compute = _resolve(monkeypatch, loadable=True)
    assert device == "cuda" and compute == "float16"


def test_low_vram_gpu_picks_int8_float16(monkeypatch):
    assert _resolve(monkeypatch, loadable=True, vram=4096) == ("cuda", "int8_float16")
    assert _resolve(monkeypatch, loadable=True, vram=None) == ("cuda", "float16")   # unknown
    # an explicit GPU type is kept
    monkeypatch.setattr(tr, "_cuda_vram_mib", lambda: 2048)
    t = tr.Transcriber(ModelConfig(device="cuda", compute_type="float16"))
    assert t._resolve_device() == ("cuda", "float16")


def test_auto_without_gpu_is_cpu(monkeypatch):
    assert _resolve(monkeypatch, gpus=0, loadable=True)[0] == "cpu"


def test_explicit_cuda_is_kept_even_without_dlls(monkeypatch):
    # runtime fallback (not the resolver) handles a real failure for an explicit choice
    assert _resolve(monkeypatch, device="cuda", loadable=False)[0] == "cuda"


def test_probe_needs_a_runtime_source_and_a_loadable_dll(monkeypatch):
    monkeypatch.setattr(tr.sys, "platform", "win32")
    monkeypatch.setattr(tr, "_cuda_dirs_present", lambda: False)
    assert tr.cuda_runtime_loadable() is False
    monkeypatch.setattr(tr, "_cuda_dirs_present", lambda: True)
    import ctypes

    calls = []
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: calls.append(name) or object(), raising=False)
    assert tr.cuda_runtime_loadable() is True and calls == ["cublas64_12.dll"]

    def boom(_name):
        raise OSError("not found")

    monkeypatch.setattr(ctypes, "WinDLL", boom, raising=False)
    assert tr.cuda_runtime_loadable() is False


# ---------------------------------------------------------------- hint card (offscreen Qt)
QtCore = pytest.importorskip("PyQt6.QtCore")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

from ecoa.ui import gpu_hint  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _settings(tmp: str):
    return QtCore.QSettings(os.path.join(tmp, "ecoa-test.ini"), QtCore.QSettings.Format.IniFormat)


def _launch(settings, card, kind="auto"):
    """What PremiumUI.show_gpu_hint does on every launch."""
    if gpu_hint.should_show(settings, kind):
        gpu_hint.mark_shown(settings, kind)
        card.show_hint(kind)
    return not card.isHidden()


def test_hint_shown_then_never_again_after_dismiss(app):
    with tempfile.TemporaryDirectory() as tmp:
        s = _settings(tmp)
        card = gpu_hint.GpuHintNotice()
        card.neverRequested.connect(lambda: gpu_hint.mark_never(s))
        assert _launch(s, card) is True
        assert "NVIDIA" in card.title.text() and "570" in card.detail.text()
        card.btn_never.click()                       # "Não mostrar de novo"
        assert card.isHidden()
        again = gpu_hint.GpuHintNotice()
        assert _launch(_settings(tmp), again) is False   # new launch, same INI


def test_hint_is_capped_even_if_ignored(app):
    with tempfile.TemporaryDirectory() as tmp:
        s = _settings(tmp)
        shown = [_launch(s, gpu_hint.GpuHintNotice()) for _ in range(gpu_hint.MAX_AUTO_SHOWS + 2)]
        assert shown == [True] * gpu_hint.MAX_AUTO_SHOWS + [False] * 2


def test_cuda_hint_is_actionable_and_not_suppressed(app):
    with tempfile.TemporaryDirectory() as tmp:
        s = _settings(tmp)
        gpu_hint.mark_never(s)                       # "auto" opt-out must not hide the explicit case
        card = gpu_hint.GpuHintNotice()
        asked = []
        card.enableRequested.connect(lambda: asked.append(True))
        assert _launch(s, card, "cuda") is True
        assert card.btn_enable.text() == f"Baixar e ativar ({gpu_hint.gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL})" and card.btn_never.isHidden()
        card.btn_enable.click()
        assert asked == [True] and card.isHidden()


def test_final_beam_follows_resolved_device_unless_configured():
    t = tr.Transcriber(ModelConfig())                  # default 0 = by device
    t._device = "cpu"
    assert t._decode_options(True, None)["beam_size"] == tr.CPU_FINAL_BEAM == 2
    t._device = "cuda"
    assert t._decode_options(True, None)["beam_size"] == tr.CUDA_FINAL_BEAM == 5
    assert t._decode_options(False, None)["beam_size"] == 1      # partials stay greedy
    t.cfg.final_beam_size = 3                          # an explicit value wins on any device
    t._device = "cpu"
    assert t._decode_options(True, None)["beam_size"] == 3
    assert t.cfg.final_beam_size == 3                  # the saved config is never mutated
