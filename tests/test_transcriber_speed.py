"""Encoder-output reuse (language detection without a second encoder pass) and the Moonshine model.

Fakes only: no model files, no sherpa-onnx native code.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ecoa.infrastructure import model_catalog, sherpa_backend  # noqa: E402
from ecoa.infrastructure.transcriber import _reuse_encoder_output  # noqa: E402


class _FakeWhisper:
    def __init__(self) -> None:
        self.calls = 0

    def encode(self, features: np.ndarray) -> object:
        self.calls += 1
        return object()


def test_same_window_is_encoded_once() -> None:
    model = _FakeWhisper()
    _reuse_encoder_output(model)
    detect = np.random.rand(80, 3000).astype(np.float32)
    decode = detect.copy()
    decode[:, 500] = 0.0                      # detection input has one extra real frame
    out = model.encode(detect)
    assert model.encode(decode) is out and model.calls == 1
    assert model.encode(decode.copy()) is out and model.calls == 1   # re-decode, same window


def test_different_window_is_encoded_again() -> None:
    model = _FakeWhisper()
    _reuse_encoder_output(model)
    a = np.random.rand(80, 3000).astype(np.float32)
    b = a.copy()
    b[:, 400:402] = 0.0                       # 2 frames = newer partial audio
    first = model.encode(a)
    assert model.encode(b) is not first and model.calls == 2
    assert model.encode(np.random.rand(1, 80, 3000).astype(np.float32)) is not None
    assert model.calls == 3


def test_moonshine_is_english_only_sherpa_model(monkeypatch) -> None:
    spec = model_catalog.get_spec("moonshine-base-en")
    assert spec.backend == "sherpa" and spec.kind == "moonshine" and spec.supports == ("en",)
    assert spec.size_bytes < 200_000_000 and model_catalog.DEFAULT_MODEL != spec.id
    seen: dict = {}
    fake = SimpleNamespace(OfflineRecognizer=SimpleNamespace(
        from_moonshine_v2=lambda **kw: seen.update(kw) or object()))
    monkeypatch.setattr(sherpa_backend, "sherpa_onnx", fake)
    sherpa_backend.SherpaModel(Path("m"), "moonshine", spec.id)
    assert Path(seen["encoder"]).name == "encoder_model.ort"
    assert Path(seen["decoder"]).name == "decoder_model_merged.ort"
    assert {Path(f.name).name for f in spec.files} == {"tokens.txt", "encoder_model.ort",
                                                       "decoder_model_merged.ort"}
