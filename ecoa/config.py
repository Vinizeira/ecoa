"""Compatibility facade for settings and the legacy load/save API."""
from __future__ import annotations

from .application.settings import (
    AudioConfig,
    HotkeyConfig,
    ModelConfig,
    TextConfig,
    UIConfig,
    AppConfig as _AppConfig,
)
from .infrastructure.configuration import ConfigStore
from .infrastructure.paths import APP_DIR, APP_NAME


class AppConfig(_AppConfig):
    @classmethod
    def load(cls) -> AppConfig:
        return ConfigStore().load(config_type=cls)

    def save(self) -> None:
        ConfigStore().save(self)


__all__ = [
    "APP_DIR",
    "APP_NAME",
    "AppConfig",
    "AudioConfig",
    "ConfigStore",
    "HotkeyConfig",
    "ModelConfig",
    "TextConfig",
    "UIConfig",
]
