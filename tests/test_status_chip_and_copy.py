"""Docked status chip shows whole words, and "Copiar" stays readable on the focused card.

Offscreen with a temp INI QSettings: never opens a window nor touches the user's registry.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtGui = pytest.importorskip("PyQt6.QtGui")
QtTest = pytest.importorskip("PyQt6.QtTest")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

from ecoa.ui import app_window  # noqa: E402
from ecoa.ui.settings_dialog import ACCENT_SWATCHES  # noqa: E402
from ecoa.ui.theme import Theme, apply_theme, contrast_ratio, current_theme  # noqa: E402
from ecoa.ui.windows import DockedWindow  # noqa: E402

STATES = [("loading", None, "", True), ("loading", 0.45, "", True), ("loading", None, "download", True),
          ("ready", None, "", True), ("ready", None, "", False), ("listening", None, "", True),
          ("processing", None, "", True), ("error", None, "", True)]


@pytest.fixture
def ui(app, tmp_path, monkeypatch):
    path = str(tmp_path / "ecoa-test.ini")
    monkeypatch.setattr(app_window, "QSettings",
                        lambda *_a: QtCore.QSettings(path, QtCore.QSettings.Format.IniFormat))
    u = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    u.dock.show()
    app.processEvents()
    try:
        yield u
    finally:
        for animation in list(u._anims):
            animation.stop()
        u.dock.close()
        u.dock.deleteLater()
        u.pill.deleteLater()
        u.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("width", [DockedWindow.DEFAULT_W, DockedWindow.MIN_W])
def test_status_chip_never_elides(ui, app, width, history):
    if not QtGui.QFontDatabase.families():
        pytest.skip("no fonts loaded (set QT_QPA_FONTDIR): label metrics would be meaningless")
    if history:
        ui.dock.history.commit_final(1, "Um trecho.", "pt")
    ui.dock._width = width
    ui.dock._apply_geometry()
    for key, progress, detail, model_ready in STATES:
        ui.on_state(SimpleNamespace(state=key, progress=progress, detail=detail, model_ready=model_ready))
        QtTest.QTest.qWait(30)                  # nested layouts take a few passes to settle
        chip = ui.dock.state_label
        shown = chip.shown_text()
        assert shown in (chip.text(), *chip._shorter), (key, width, shown)   # a whole word, never cut
        if key == "ready" and model_ready and width == DockedWindow.DEFAULT_W and not history:
            assert shown == "Pronto para falar"       # no history: no mascot, the long text fits
        assert ui.dock.mascot.isVisible() == history, (key, width)
        if not (history and key == "error"):    # the error banner's buttons widen a 320 px dock, not the chip
            assert ui.dock.panel.glass_rect().width() == width, key


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("accent", ACCENT_SWATCHES)
def test_copy_button_contrast_on_the_focused_card(ui, app, theme, accent):
    before = current_theme()
    apply_theme(Theme(theme, accent))
    try:
        ui.dock.history.commit_final(1, "Um trecho.", "pt")
        card = ui.dock.history._cards[-1]
        card.body.setFocus()
        app.processEvents()
        assert card._focused
        fill = current_theme().rgba("primary")
        assert contrast_ratio(current_theme().rgba("on_primary"), fill) >= 4.5
        for button_state in ("Copiar", "Copiado"):
            if button_state == "Copiado":
                card.copy_text()
            img = card.btn_copy.icon().pixmap(14, 14).toImage()
            solid = [c for x in range(img.width()) for y in range(img.height())
                     if (c := img.pixelColor(x, y)).alpha() >= 128]
            assert solid, button_state
            assert all(contrast_ratio((c.red(), c.green(), c.blue()), fill) >= 3 for c in solid), button_state
    finally:
        apply_theme(before)
