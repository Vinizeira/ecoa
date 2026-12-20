"""Docked window at its minimum width keeps that width once history exists: "Ler em voz alta"
moves from the header into the "more" menu instead of growing the window.

Offscreen, with an INI QSettings in a temp dir: never opens a window on the desktop nor
touches the user's registry settings.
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
pytest.importorskip("PyQt6.QtWidgets")

from ecoa.ui import app_window  # noqa: E402

READ = "Ler em voz alta"


@pytest.fixture
def make_ui(tmp_path, monkeypatch):
    path = str(tmp_path / "ecoa-test.ini")
    make = lambda *_a: QtCore.QSettings(path, QtCore.QSettings.Format.IniFormat)  # noqa: E731
    monkeypatch.setattr(app_window, "QSettings", make)
    made = []

    def build(width):
        make().setValue("dock/width", width)
        ui = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
        made.append(ui)
        ui.set_view("docked")
        ui.show()
        ui.on_transcript(SimpleNamespace(utterance_id=1, text="Um trecho.", is_final=True))
        QtCore.QCoreApplication.processEvents()
        return ui

    yield build
    for ui in made:
        for animation in list(ui._anims):
            animation.stop()
        ui.pill.deleteLater()
        ui.dock.deleteLater()
        ui.deleteLater()
    QtCore.QCoreApplication.processEvents()


def _menu_item(ui, text):
    return [a for a in ui._quick_positions_menu.actions() if a.text() == text and a.isVisible()]


def test_min_width_with_history_moves_read_aloud_into_more_menu(app, make_ui):
    ui = make_ui(320)
    dock = ui.dock
    assert dock.panel.glass_rect().width() == 320, "history must not grow the window"
    assert dock.btn_read.isHidden()
    assert dock.btn_listen.isVisible() and dock.btn_settings.isVisible()
    assert dock.btn_more.isVisible() and dock.btn_close.isVisible()
    [item] = _menu_item(ui, READ)
    assert item.isEnabled()
    hits = []
    dock.requestReadAloud.connect(lambda: hits.append(True))
    item.trigger()
    assert hits == [True]


def test_default_width_keeps_read_aloud_icon_and_out_of_menu(app, make_ui):
    ui = make_ui(440)
    assert ui.dock.panel.glass_rect().width() == 440
    assert ui.dock.btn_read.isVisible() and ui.dock.btn_focus.isVisible()
    assert _menu_item(ui, READ) == []


def test_live_resize_collapses_and_restores(app, make_ui):
    ui = make_ui(440)
    dock = ui.dock
    seen = []
    for w in (320, 380, 440, 360, 320, 440):
        dock._width = w
        dock._apply_geometry()
        QtCore.QCoreApplication.processEvents()
        assert dock.panel.glass_rect().width() == w, w
        assert dock.header.layout().minimumSize().width() <= dock.header.width(), w
        assert dock.btn_read.isHidden() == bool(_menu_item(ui, READ)), w
        seen.append(dock.btn_read.isHidden())
    assert seen[0] and not seen[2] and not seen[-1]
