"""The error banner fits the width the user chose, and the status chip hugs its word.

Offscreen with a temp INI QSettings: never opens a window nor touches the user's registry.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtGui = pytest.importorskip("PyQt6.QtGui")
QtTest = pytest.importorskip("PyQt6.QtTest")

from ecoa.ui.theme import Theme, apply_theme, current_theme  # noqa: E402
from ecoa.ui.ui_components import ui_font  # noqa: E402

from test_status_chip_and_copy import STATES, ui  # noqa: E402,F401  (same fixture)

LONG = ("Não foi possível abrir o microfone selecionado porque outro programa está usando o dispositivo. "
        r"Detalhe: C:\Users\alguem\AppData\Local\Ecoa\logs\ecoa-audio-device-error.log")


def _state(u, key, progress=None, detail="", model_ready=True, message=""):
    u.on_state(SimpleNamespace(state=key, progress=progress, detail=detail, model_ready=model_ready,
                               message=message))
    QtTest.QTest.qWait(30)


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("history", [False, True])
def test_error_banner_never_widens_the_window(ui, app, theme, history):
    before = current_theme()
    apply_theme(Theme(theme, "#FFC229"))
    try:
        if history:
            ui.dock.history.commit_final(1, "Um trecho.", "pt")
        for width in (320, 360, 391, 440):
            _state(ui, "ready")
            ui.dock._width = width
            ui.dock._apply_geometry()
            _state(ui, "error", message=LONG)
            assert ui.dock.banner.isVisible() == history
            assert ui.dock.panel.glass_rect().width() == width
    finally:
        apply_theme(before)


@pytest.mark.parametrize("history", [False, True])
def test_status_chip_hugs_its_word_with_slack(ui, app, history):
    if not QtGui.QFontDatabase.families():
        pytest.skip("no fonts loaded (set QT_QPA_FONTDIR): label metrics would be meaningless")
    if history:
        ui.dock.history.commit_final(1, "Um trecho.", "pt")
    metrics = QtGui.QFontMetricsF(ui_font(12))
    for width in (320, 440):
        _state(ui, "ready")
        ui.dock._width = width
        ui.dock._apply_geometry()
        for state in STATES:
            _state(ui, *state)
            label = ui.dock.state_label
            spare = label.width() - metrics.horizontalAdvance(label.shown_text())
            assert 2 <= spare < 4, (width, state, label.shown_text(), spare)
