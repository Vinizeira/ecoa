"""Typed application settings, independent of persistence and environment access."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class AudioConfig:
    sample_rate: int = 16_000
    channels: int = 1
    frame_ms: int = 30
    device: int | str | None = None
    max_queue_frames: int = 2_000
    vad_backend: str = "webrtc"
    vad_aggressiveness: int = 2
    energy_threshold: float = 0.012
    pre_roll_ms: int = 300
    silence_to_end_ms: int = 1_200
    min_speech_ms: int = 250
    max_segment_s: float = 30.0
    partial_interval_s: float = 0.25
    overlap_s: float = 1.0
    auto_stop_silence_s: int = 0


@dataclass
class ModelConfig:
    model_size: str = "small"
    device: str = "auto"
    compute_type: str = "int8"
    language: str | None = None
    auto_languages: list[str] = field(default_factory=lambda: ["en", "pt", "es"])
    beam_size: int = 1
    final_beam_size: int = 0        # 0 = by device (transcriber: 2 on CPU, 5 on CUDA)
    cpu_threads: int = 0
    use_internal_vad: bool = True
    initial_prompt: str | None = "Ecoa."
    idle_unload_min: int = 15


@dataclass
class UIConfig:
    opacity: float = 0.88
    width: int = 560
    max_lines: int = 6
    font_family: str = "Segoe UI"
    font_size: int = 13
    start_mode: str = "typing"
    native_backdrop: bool = False
    meeting_mode: bool = False


@dataclass
class HotkeyConfig:
    push_to_talk: str = "<ctrl>+<alt>+<space>"
    toggle_listen: str = "<ctrl>+<alt>+l"
    toggle_mode: str = "<ctrl>+<alt>+m"
    toggle_visibility: str = "<ctrl>+<alt>+e"
    read_aloud: str = "<ctrl>+<alt>+r"
    typing_method: str = "paste"


@dataclass
class TextConfig:
    remove_fillers: bool = True
    vocabulary: list[dict] = field(default_factory=list)
    correction_suggestions: bool = False
    window_title_hint: bool = False
    ai_cleanup: bool = False
    ai_model: str = "claude-haiku-5-5"
    ai_timeout_s: float = 6.0
    writing_profile: str = "standard"
    personal_templates: list[dict] = field(default_factory=list)
    active_template: str = ""


@dataclass
class AppConfig:
    audio: AudioConfig = field(default_factory=AudioConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    hotkeys: HotkeyConfig = field(default_factory=HotkeyConfig)
    text: TextConfig = field(default_factory=TextConfig)
    history_db: Path = field(default_factory=lambda: Path.home() / ".ecoa" / "history.sqlite3")
