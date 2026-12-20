"""
sherpa-onnx backend: NVIDIA Parakeet / Nemotron, SenseVoice and Moonshine models behind the same small
interface as ``faster_whisper.WhisperModel.transcribe`` so :class:`ecoa.infrastructure.transcriber.Transcriber`
keeps one code path (hallucination filter, language handling, CPU fallback).

``SherpaModel.transcribe(audio, **kwargs)`` returns ``(segments, info)`` where each segment has
``text`` / ``no_speech_prob`` / ``avg_logprob`` / ``compression_ratio`` and ``info`` has
``language`` / ``language_probability`` / ``all_language_probs``. Whisper-only options
(beam size, temperature, prompts, VAD) are ignored.

Language support per model kind:

* ``nemo_offline`` (Parakeet TDT): no language input, the model writes whatever it hears;
* ``nemo_online`` (Nemotron 3.5 / Parakeet Unified, streaming exports): the whole segment is
  fed to one stream; Nemotron 3.5 takes a per-stream ``language`` option ("auto" or a code);
* ``sense_voice``: ``language`` = auto | zh | en | ja | ko | yue, reported back in the result;
* ``moonshine`` (Moonshine v2, Useful Sensors): one language per model, no language input.

The Windows pip wheel of sherpa-onnx is CPU-only, so these models always run on the CPU.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

try:
    import sherpa_onnx  # type: ignore[import-not-found]
except Exception as _exc:  # missing or broken native install
    sherpa_onnx = None  # type: ignore[assignment]
    SHERPA_IMPORT_ERROR: Exception | None = _exc
else:
    SHERPA_IMPORT_ERROR = None

SAMPLE_RATE = 16_000
_SENSE_VOICE_LANGS = {"zh", "en", "ja", "ko", "yue"}


@dataclass
class _Segment:
    text: str
    no_speech_prob: float = 0.0
    avg_logprob: float = 0.0
    compression_ratio: float = 0.0


@dataclass
class _Info:
    language: str | None = None
    language_probability: float = 0.0
    all_language_probs: list[tuple[str, float]] | None = field(default=None)


def available() -> bool:
    return sherpa_onnx is not None


def _threads() -> int:
    # More is slower: on hybrid (P/E-core) CPUs ONNX Runtime with 8-16 threads ran these
    # 0.6B models at RTF 1.5-2.5, with 4 threads at RTF 0.1-0.35.
    return max(1, min(4, (os.cpu_count() or 4) // 2))


class SherpaModel:
    """One loaded sherpa-onnx recognizer (not thread-safe: the Transcriber's lock covers it)."""

    def __init__(self, root: Path, kind: str, model_id: str = "") -> None:
        if sherpa_onnx is None:
            raise RuntimeError(f"sherpa-onnx não está instalado ({SHERPA_IMPORT_ERROR}). "
                               "Instale com: pip install sherpa-onnx")
        self.kind = kind
        self.model_id = model_id
        self._lock = threading.Lock()
        tokens = str(root / "tokens.txt")
        if kind == "nemo_offline":
            self._rec = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(root / "encoder.int8.onnx"), decoder=str(root / "decoder.int8.onnx"),
                joiner=str(root / "joiner.int8.onnx"), tokens=tokens, num_threads=_threads(),
                model_type="nemo_transducer", decoding_method="greedy_search")
        elif kind == "nemo_online":
            self._rec = sherpa_onnx.OnlineRecognizer.from_transducer(
                tokens=tokens, encoder=str(root / "encoder.int8.onnx"),
                decoder=str(root / "decoder.int8.onnx"), joiner=str(root / "joiner.int8.onnx"),
                num_threads=_threads(), decoding_method="greedy_search")
        elif kind == "sense_voice":
            self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(root / "model.int8.onnx"), tokens=tokens, num_threads=_threads(),
                language="auto", use_itn=True)
        elif kind == "moonshine":
            # Moonshine v2 exports (encoder + merged decoder, ONNX Runtime .ort format).
            self._rec = sherpa_onnx.OfflineRecognizer.from_moonshine_v2(
                encoder=str(root / "encoder_model.ort"), decoder=str(root / "decoder_model_merged.ort"),
                tokens=tokens, num_threads=_threads())
        else:
            raise ValueError(f"unknown sherpa model kind {kind!r}")

    # ------------------------------------------------------------------ decoding
    def _offline(self, audio: np.ndarray) -> tuple[str, str | None]:
        stream = self._rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, audio)
        self._rec.decode_stream(stream)
        res = stream.result
        lang = (getattr(res, "lang", "") or "").strip("<|>").lower() or None
        return str(getattr(res, "text", "") or ""), lang

    def _online(self, audio: np.ndarray, language: str | None) -> str:
        stream = self._rec.create_stream()
        if language is not None:
            try:
                stream.set_option("language", language)
            except Exception:  # models without a language input
                pass
        stream.accept_waveform(SAMPLE_RATE, audio)
        # trailing silence flushes the last chunk through the streaming encoder
        stream.accept_waveform(SAMPLE_RATE, np.zeros(int(0.8 * SAMPLE_RATE), dtype=np.float32))
        stream.input_finished()
        while self._rec.is_ready(stream):
            self._rec.decode_stream(stream)
        return str(self._rec.get_result(stream) or "")

    def transcribe(self, audio: np.ndarray, **kwargs: Any) -> tuple[list[_Segment], _Info]:
        audio = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        language = kwargs.get("language")
        with self._lock:
            if self.kind == "nemo_online":
                lang_opt = language if (language and "nemotron" in self.model_id) else (
                    "auto" if "nemotron" in self.model_id else None)
                text, detected = self._online(audio, lang_opt), None
            else:
                text, detected = self._offline(audio)
        text = " ".join(text.replace("<unk>", "").split())
        if self.kind == "sense_voice":
            text = text.replace("<|", "").replace("|>", "")
            if text.isupper():          # English comes out ALL CAPS; TextCleaner re-capitalises
                text = text.lower()
        info = _Info(language=detected or language, language_probability=1.0 if (detected or language) else 0.0)
        return ([_Segment(text)] if text else []), info

    def detect_language(self, audio: np.ndarray) -> tuple[str | None, float, list[tuple[str, float]]]:
        return None, 0.0, []
