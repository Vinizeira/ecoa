"""JSON and environment-backed persistence for application settings."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, fields
from pathlib import Path

from ecoa.application.settings import AppConfig, AudioConfig, HotkeyConfig
from ecoa.infrastructure.hotkeys import canonical_combo
from ecoa.infrastructure.paths import APP_DIR

_SECTIONS = ("audio", "model", "ui", "hotkeys", "text")


class ConfigStore:
    def __init__(self, app_dir: Path = APP_DIR) -> None:
        self.app_dir = Path(app_dir)

    def load(self, config_type: type[AppConfig] = AppConfig) -> AppConfig:
        cfg = config_type()
        cfg.history_db = self.app_dir / "history.sqlite3"
        path = self.app_dir / "config.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                for section in _SECTIONS:
                    sub = getattr(cfg, section)
                    for key, value in data.get(section, {}).items():
                        if hasattr(sub, key):
                            setattr(sub, key, value)
            except (OSError, ValueError) as exc:
                print(f"[config] ignoring invalid {path}: {exc}")
        self._migrate(cfg)
        self._apply_env(cfg)
        return cfg

    def save(self, cfg: AppConfig) -> None:
        self.app_dir.mkdir(parents=True, exist_ok=True)
        data = {section: asdict(getattr(cfg, section)) for section in _SECTIONS}
        (self.app_dir / "config.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    @staticmethod
    def _migrate(cfg: AppConfig) -> None:
        if cfg.hotkeys.toggle_visibility == "<ctrl>+<alt>+h":
            cfg.hotkeys.toggle_visibility = HotkeyConfig().toggle_visibility
        # 500-700 ms split thought pauses; 3000 (0.1.8-0.1.12) waited too long before typing on CPU.
        if cfg.audio.silence_to_end_ms in (500, 700, 3_000):
            cfg.audio.silence_to_end_ms = AudioConfig().silence_to_end_ms
        if cfg.audio.partial_interval_s in (0.4, 1.0):
            cfg.audio.partial_interval_s = AudioConfig().partial_interval_s
        # 5 was the saved default before the device-aware 0 (beam 2 on CPU, 5 on CUDA); no UI sets it.
        if cfg.model.final_beam_size == 5:
            cfg.model.final_beam_size = 0
        # read_aloud is new: its default must not steal a combo the user already gave another action.
        hk = cfg.hotkeys
        taken = {canonical_combo(v) for k, v in vars(hk).items() if k not in ("read_aloud", "typing_method") and v}
        if canonical_combo(hk.read_aloud) in taken:
            hk.read_aloud = next((c for c in ("<ctrl>+<alt>+t", "<ctrl>+<alt>+y") if canonical_combo(c) not in taken), "")

    @staticmethod
    def _apply_env(cfg: AppConfig) -> None:
        for section in (getattr(cfg, name) for name in _SECTIONS):
            for setting in fields(section):
                raw = os.environ.get(
                    f"ECOA_{setting.name.upper()}",
                    os.environ.get(f"WF_{setting.name.upper()}"),
                )
                if raw is None:
                    continue
                current = getattr(section, setting.name)
                if isinstance(current, (list, dict)):
                    continue
                if isinstance(current, bool):
                    value = raw.lower() in ("1", "true", "yes", "on")
                elif isinstance(current, int):
                    value = int(raw)
                elif isinstance(current, float):
                    value = float(raw)
                else:
                    value = None if raw.lower() in ("", "none", "null") else raw
                setattr(section, setting.name, value)
