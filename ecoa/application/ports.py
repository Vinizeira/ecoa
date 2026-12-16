"""Ports required by application use cases."""
from __future__ import annotations

from typing import Protocol

from .settings import AppConfig


class FinalTextCleanup(Protocol):
    """Optional final-only text enhancement supplied by an infrastructure adapter."""

    def __call__(self, text: str, language: str | None) -> str: ...


class SettingsWriter(Protocol):
    """Persistence capability used when runtime settings change."""

    def save(self, config: AppConfig) -> None: ...
