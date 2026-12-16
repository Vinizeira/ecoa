"""
Central configuration for Ecoa.

Every tunable lives here so the rest of the code never hard-codes magic numbers.
Values can be overridden through environment variables (ECOA_<FIELD_NAME>, with WF_<FIELD_NAME> as a fallback) or by
editing ~/.ecoa/config.json (created on first run).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "Ecoa"
APP_DIR = Path(os.environ.get("ECOA_HOME", os.environ.get("WF_HOME", Path.home() / ".ecoa")))


@dataclass
class AudioConfig:
    sample_rate: int = 16_000          # Whisper is trained on 16 kHz mono
    channels: int = 1
    frame_ms: int = 30                 # VAD frame size (webrtcvad accepts 10/20/30 ms)
    device: int | str | None = None    # None = system default input
    max_queue_frames: int = 2_000      # ~60 s of 30 ms frames before back-pressure drops
    # --- VAD / segmentation ---
    vad_backend: str = "webrtc"        # "webrtc" | "energy" (auto-fallback if webrtcvad missing)
    vad_aggressiveness: int = 2        # webrtcvad 0..3
    energy_threshold: float = 0.012    # RMS threshold for the energy fallback
    pre_roll_ms: int = 300             # audio kept *before* speech onset (avoids clipped words)
    silence_to_end_ms: int = 700       # trailing silence that closes an utterance
    min_speech_ms: int = 250           # discard blips shorter than this
    max_segment_s: float = 30.0        # hard cap = Whisper's native 30 s window
    partial_interval_s: float = 1.0    # emit a "partial" window every N s while speaking
    overlap_s: float = 1.0             # overlap carried into the next window on forced cuts


@dataclass
class ModelConfig:
    model_size: str = "small"          # tiny | base | small | medium | large-v3 | distil-large-v3
    device: str = "auto"               # "auto" | "cpu" | "cuda"
    compute_type: str = "int8"         # int8 on CPU, float16/int8_float16 on CUDA
    language: str | None = None        # None = auto-detect; e.g. "pt", "en"
    beam_size: int = 1                 # greedy for partials; finals use final_beam_size
    final_beam_size: int = 5
    cpu_threads: int = 0               # 0 = let CTranslate2 decide
    use_internal_vad: bool = True      # faster-whisper's bundled Silero VAD on each segment
    initial_prompt: str | None = "Ecoa."  # custom vocabulary / style hint
    idle_unload_min: int = 10          # free the model after N idle minutes (0 = never)


@dataclass
class UIConfig:
    opacity: float = 0.88
    width: int = 560
    max_lines: int = 6
    font_family: str = "Segoe UI"
    font_size: int = 13
    start_mode: str = "overlay"        # "overlay" | "typing"
    native_backdrop: bool = False      # experimental Windows acrylic behind the docked window


@dataclass
class HotkeyConfig:
    push_to_talk: str = "<ctrl>+<alt>+<space>"   # hold-to-talk (typing mode)
    toggle_listen: str = "<ctrl>+<alt>+l"        # start/stop continuous listening
    toggle_mode: str = "<ctrl>+<alt>+m"          # overlay <-> typing
    toggle_visibility: str = "<ctrl>+<alt>+e"    # show / hide the window (tray-first)
    typing_method: str = "paste"                  # "paste" (clipboard, fast) | "type" (keystrokes)


@dataclass
class AppConfig:
    audio: AudioConfig = field(default_factory=AudioConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    hotkeys: HotkeyConfig = field(default_factory=HotkeyConfig)
    history_db: Path = APP_DIR / "history.sqlite3"

    # ------------------------------------------------------------------ I/O
    @classmethod
    def load(cls) -> "AppConfig":
        cfg = cls()
        path = APP_DIR / "config.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                for section in ("audio", "model", "ui", "hotkeys"):
                    sub = getattr(cfg, section)
                    for k, v in data.get(section, {}).items():
                        if hasattr(sub, k):
                            setattr(sub, k, v)
            except (OSError, ValueError) as exc:  # corrupt config must never block startup
                print(f"[config] ignoring invalid {path}: {exc}")
        cfg._migrate()
        cfg._apply_env()
        return cfg

    def _migrate(self) -> None:
        """Upgrade values written by older versions."""
        if self.hotkeys.toggle_visibility == "<ctrl>+<alt>+h":     # old default -> new default
            self.hotkeys.toggle_visibility = HotkeyConfig().toggle_visibility

    def save(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        data = {s: asdict(getattr(self, s)) for s in ("audio", "model", "ui", "hotkeys")}
        (APP_DIR / "config.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _apply_env(self) -> None:
        """ECOA_* overrides take precedence; WF_* names remain supported as fallbacks."""
        for section in (self.audio, self.model, self.ui, self.hotkeys):
            for f in fields(section):
                raw = os.environ.get(f"ECOA_{f.name.upper()}", os.environ.get(f"WF_{f.name.upper()}"))
                if raw is None:
                    continue
                cur = getattr(section, f.name)
                if isinstance(cur, bool):
                    val = raw.lower() in ("1", "true", "yes", "on")
                elif isinstance(cur, int):
                    val = int(raw)
                elif isinstance(cur, float):
                    val = float(raw)
                else:
                    val = None if raw.lower() in ("", "none", "null") else raw
                setattr(section, f.name, val)
