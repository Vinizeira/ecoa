"""Typed pipeline contracts shared by application, adapters, and presentation."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum

import numpy as np


class AppState(str, Enum):
    LOADING = "loading"        # model downloading / loading
    READY = "ready"            # idle, model loaded, not listening
    LISTENING = "listening"    # mic open, waiting for speech
    SPEAKING = "speaking"      # VAD says the user is talking
    PROCESSING = "processing"  # final segment in inference
    ERROR = "error"


@dataclass
class AudioSegment:
    """A chunk of speech audio handed from the Segmenter to the Transcriber."""
    utterance_id: int              # same id for all partials + the final of one utterance
    audio: np.ndarray              # float32 mono, 16 kHz, range [-1, 1]
    is_final: bool
    sample_rate: int = 16_000
    started_at: float = field(default_factory=time.monotonic)   # speech onset (monotonic)
    emitted_at: float = field(default_factory=time.monotonic)   # when segmenter pushed it
    source: str = "mic"
    started_wall_at: float = field(default_factory=time.time)

    @property
    def duration_s(self) -> float:
        return len(self.audio) / float(self.sample_rate)


@dataclass
class TranscriptEvent:
    """Result of one inference pass."""
    utterance_id: int
    text: str                      # already post-processed for finals; raw-ish for partials
    is_final: bool
    language: str | None = None
    latency_ms: float = 0.0        # pure inference time
    rtf: float = 0.0               # real-time factor = inference_s / audio_s
    audio_s: float = 0.0
    time_to_text_ms: float = 0.0   # segment.emitted_at -> event ready (end-to-end, set by main)
    uncertain: bool = False       # decoder signals low confidence; prompt user review
    created_at: float = field(default_factory=time.time)        # wall clock, for history
    source: str = "mic"
    speaker: str = "Você"


@dataclass
class StatusEvent:
    state: AppState
    message: str = ""
    detail: str = ""               # e.g. "small · int8 · cpu"
    progress: float | None = None  # 0..1 for downloads, None = indeterminate
    model_ready: bool = True       # a model is loaded right now (False: lazy / unloaded after idle)
    model_name: str = ""           # active model label for the footer chip, e.g. "small · cuda"
    switching_to: str = ""         # model loading in the background while the old one keeps working
