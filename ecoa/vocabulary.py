"""Compatibility imports for vocabulary rules and the foreground-window adapter."""
from __future__ import annotations

from .domain.vocabulary import (
    VocabEntry,
    apply_corrections,
    parse_entries,
    project_from_title,
    prompt_terms,
)
from .infrastructure.windows.window_title import foreground_project_hint, foreground_window_title

__all__ = [
    "VocabEntry",
    "apply_corrections",
    "foreground_project_hint",
    "foreground_window_title",
    "parse_entries",
    "project_from_title",
    "prompt_terms",
]
