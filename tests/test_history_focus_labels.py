"""History card focus on mouse press, and long PT-BR labels not widening the dock.

Offscreen with a temp INI QSettings: never opens a window nor touches the user's registry.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtGui = pytest.importorskip("PyQt6.QtGui")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
QtTest = pytest.importorskip("PyQt6.QtTest")

from ecoa.ui.windows import DockedWindow  # noqa: E402


@pytest.fixture
def dock(app):
    with tempfile.TemporaryDirectory() as tmp:
        d = DockedWindow(QtCore.QSettings(os.path.join(tmp, "ecoa-test.ini"), QtCore.QSettings.Format.IniFormat))
        d.show()
        app.processEvents()
        try:
            yield d
        finally:
            d.close()
            d.deleteLater()
            app.processEvents()


def test_pressing_copy_keeps_the_focused_card_focused_and_copies(dock, app):
    dock.history.commit_final(1, "Um trecho.", "pt")
    app.processEvents()
    card = dock.history._cards[-1]
    card.body.setFocus()
    app.processEvents()
    assert card._focused and card.btn_copy.isVisible()

    QtTest.QTest.mousePress(card.btn_copy, QtCore.Qt.MouseButton.LeftButton)
    app.processEvents()
    assert card._focused, "a press on the card's own button must not move focus to the HistoryList"
    assert card.btn_copy.isVisible()

    QtTest.QTest.mouseRelease(card.btn_copy, QtCore.Qt.MouseButton.LeftButton)
    app.processEvents()
    assert card.btn_copy.text() == "Copiado"
    assert QtWidgets.QApplication.clipboard().text() == "Um trecho."


def test_undo_button_stays_reachable_by_tab(dock, app):
    dock.history.commit_final(1, "Um trecho.", "pt")
    card = dock.history._cards[-1]
    assert card.btn_undo.focusPolicy() & QtCore.Qt.FocusPolicy.TabFocus


@pytest.mark.parametrize("kind", ["cuda", "auto"])
@pytest.mark.parametrize("width", [DockedWindow.DEFAULT_W, DockedWindow.MIN_W])
def test_gpu_hint_labels_fit_without_widening_the_dock(dock, app, kind, width):
    if not QtGui.QFontDatabase.families():
        pytest.skip("no fonts loaded (set QT_QPA_FONTDIR): label metrics would be meaningless")
    dock._width = width
    dock._apply_geometry()
    dock.gpu_hint.show_hint(kind)
    app.processEvents()
    dock._apply_geometry()
    app.processEvents()
    assert dock.panel.glass_rect().width() == width
    for b in dock.gpu_hint.findChildren(QtWidgets.QPushButton):
        if b.isVisible():
            assert b.sizeHint().width() <= b.width(), b.text()
