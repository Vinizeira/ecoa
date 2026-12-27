"""The error banner never resizes a short window, hides no text, and reads the original message.

Offscreen with a temp INI QSettings: never opens a window nor touches the user's registry.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtGui = pytest.importorskip("PyQt6.QtGui")
QtTest = pytest.importorskip("PyQt6.QtTest")

from ecoa.ui.theme import Theme, apply_theme, current_theme  # noqa: E402

from test_status_chip_and_copy import ui  # noqa: E402,F401  (same fixture)

FIVE_LINES = ("Não foi possível abrir o microfone selecionado porque outro programa está usando o "
              "dispositivo. Feche o outro programa, confira a conexão do cabo e tente de novo em instantes.")
HUGE = " ".join([FIVE_LINES] * 6)


@pytest.fixture
def themed(ui, app):
    before = current_theme()
    apply_theme(Theme("dark", "#FFC229"))        # real paddings and fonts
    ui.dock.history.commit_final(1, "Um trecho.", "pt")
    try:
        yield ui
    finally:
        apply_theme(before)


def _state(u, key, message=""):
    u.on_state(SimpleNamespace(state=key, progress=None, detail="", model_ready=True, message=message))
    QtTest.QTest.qWait(50)


def _resize(u, width, height):
    d = u.dock
    d._anchor = "float"                          # keeps the chosen height (side anchors use the screen's)
    d._float_rect = QtCore.QRect(40, 40, width, height)
    d._width, d._height = width, height
    _state(u, "ready")
    d._apply_geometry()
    _state(u, "ready")


@pytest.mark.parametrize("width", [320, 440])
@pytest.mark.parametrize("height", [320, 400, 480, 680])
def test_error_never_resizes_and_keeps_buttons_visible(themed, width, height):
    d = themed.dock
    _resize(themed, width, height)
    size = d.size()
    for message in (FIVE_LINES, HUGE):
        _state(themed, "error", message)
        assert d.banner.isVisible()
        assert d.size() == size, message[:20]
        for button in (d.banner_retry, d.banner_mic):
            assert button.height() >= button.sizeHint().height()
            assert button.visibleRegion().boundingRect() == button.rect()
        _state(themed, "ready")
        assert d.size() == size


def test_five_line_message_is_not_cut(themed):
    if not QtGui.QFontDatabase.families():
        pytest.skip("no fonts loaded (set QT_QPA_FONTDIR): label metrics would be meaningless")
    d = themed.dock
    _resize(themed, 320, 480)
    _state(themed, "error", FIVE_LINES)
    label = d.banner_text
    assert label.visibleRegion().boundingRect().height() >= label.heightForWidth(label.width())


def test_screen_reader_gets_the_original_message(themed):
    message = r"Falha em C:\Users\alguem\x.log"
    _state(themed, "error", message)
    assert themed.dock.banner_text.accessibleName() == message   # PyQt6 does not expose QAccessible
