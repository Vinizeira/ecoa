from __future__ import annotations

import pathlib

import numpy as np


class SpeakerTracker:
    def __init__(self, model_dir: pathlib.Path | None = None) -> None:
        self.model_dir = model_dir

    def label(self, samples: np.ndarray, started_at: float) -> str:
        return "Participante"

    def reset(self) -> None:
        return None
