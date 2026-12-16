"""Windows adapter for reading the foreground application's window title."""
from __future__ import annotations

import sys

from ecoa.domain.vocabulary import project_from_title


def foreground_window_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value
    except Exception:
        return ""


def foreground_project_hint() -> str | None:
    return project_from_title(foreground_window_title())
