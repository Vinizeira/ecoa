"""
Ecoa premium UI layer (PyQt6): glass Focus pill, docked Full view, Settings dialog.

``PremiumUI`` is a drop-in replacement for ``whisperflow.gui.OverlayGUI`` (same
signals and slots) plus ``requestSettings`` / ``set_view`` / ``toggle_view``.
Importing this package works without PyQt6; constructing ``PremiumUI`` then
raises a clear RuntimeError.

``PremiumUI`` is resolved lazily (PEP 562) so ``py -m whisperflow.ui.<module>``
self-tests do not pre-import their own module through the package.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .app_window import PremiumUI

__all__ = ["PremiumUI"]


def __getattr__(name: str) -> Any:
    if name == "PremiumUI":
        from .app_window import PremiumUI

        return PremiumUI
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
