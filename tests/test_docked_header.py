"""Docked window header: the one-click "back to the pill" button must stay visible.

Runs offscreen with an in-memory QSettings file, so it never opens a window on the
desktop nor touches the user's registry settings.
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
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

from ecoa.ui.windows import DockedWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _settings(tmp: str):
    return QtCore.QSettings(os.path.join(tmp, "ecoa-test.ini"), QtCore.QSettings.Format.IniFormat)


def test_focus_button_in_header_switches_to_pill(app):
    with tempfile.TemporaryDirectory() as tmp:
        dock = DockedWindow(_settings(tmp))
        try:
            dock.resize(420, 720)
            dock.show()
            app.processEvents()
            assert dock.btn_focus.isVisible(), "the 'back to pill' button must be in the header"
            hits = []
            dock.requestFocusView.connect(lambda: hits.append(True))
            dock.btn_focus.click()
            app.processEvents()
            assert hits == [True]
        finally:
            dock.close()
            dock.deleteLater()
            app.processEvents()
