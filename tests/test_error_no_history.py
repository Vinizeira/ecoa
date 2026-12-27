"""Without history the error keeps the window size too, and the scrolling message shows its focus.

Offscreen with a temp INI QSettings: never opens a window nor touches the user's registry.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtGui = pytest.importorskip("PyQt6.QtGui")
QtTest = pytest.importorskip("PyQt6.QtTest")

from ecoa.ui.theme import Theme, apply_theme, current_theme  # noqa: E402

from test_error_banner_height import HUGE, _resize, _state, themed  # noqa: E402,F401
from test_status_chip_and_copy import ui  # noqa: E402,F401  (same fixture)


@pytest.fixture
def empty(ui, app):
    before = current_theme()
    apply_theme(Theme("dark", "#FFC229"))
    try:
        yield ui
    finally:
        apply_theme(before)


@pytest.mark.parametrize("width", [320, 440])
@pytest.mark.parametrize("height", [320, 480, 680])
def test_error_without_history_never_resizes(empty, width, height):
    d = empty.dock
    _resize(empty, width, height)
    size = d.size()
    for message in ("Falha no áudio.", HUGE):
        _state(empty, "error", message)
        assert d.size() == size, message[:20]
        for button in (d.empty.button, d.empty.button_mic):
            assert button.visibleRegion().boundingRect() == button.rect()
        _state(empty, "ready")
        assert d.size() == size
        assert d.empty.mascot.isVisible()
        assert d.empty.help_scroll.focusPolicy() == QtCore.Qt.FocusPolicy.NoFocus   # no stray ring


def test_scrolling_message_shows_keyboard_focus(themed, app):
    d = themed.dock
    _resize(themed, 320, 480)
    _state(themed, "error", HUGE)
    area = d.banner_text.parentWidget().parentWidget()       # label -> viewport -> scroll area
    d.activateWindow()

    def edge():
        app.processEvents()
        return area.grab().toImage().pixelColor(area.width() // 2, 0)

    plain = edge()
    area.setFocus(QtCore.Qt.FocusReason.TabFocusReason)
    assert area.hasFocus()
    assert edge() != plain
