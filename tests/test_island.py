"""Focus pill as an "island": hidden when idle, up while dictating, lingers on the result.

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
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
QtGui = pytest.importorskip("PyQt6.QtGui")
QtTest = pytest.importorskip("PyQt6.QtTest")

from ecoa.ui import app_window  # noqa: E402
from ecoa.presentation import overlay as classic_overlay  # noqa: E402
from ecoa.ui.windows import (  # noqa: E402
    ISLAND_DEFAULT_W,
    ISLAND_MAX_W,
    ISLAND_MIN_W,
    FocusPill,
    SHADOW,
    island_origin,
    island_position_origin,
)


@pytest.fixture
def ini(tmp_path, monkeypatch):
    path = str(tmp_path / "ecoa-test.ini")
    make = lambda *_a: QtCore.QSettings(path, QtCore.QSettings.Format.IniFormat)  # noqa: E731
    monkeypatch.setattr(app_window, "QSettings", make)
    return make


def _state(ui, key):
    ui.on_state(SimpleNamespace(state=key, model_ready=True))


def _text(ui, text, final):
    ui.on_transcript(SimpleNamespace(utterance_id=1, text=text, is_final=final))


def _hidden(ui, timeout_ms=3000):
    """Wait for the linger timer + fade-out to hide the pill."""
    for _ in range(timeout_ms // 20):
        if not ui.pill.isVisible():
            return True
        QtTest.QTest.qWait(20)
    return False


def _dispose_ui(ui, app):
    for animation in list(ui._anims):
        animation.stop()
        animation.deleteLater()
    ui._anims.clear()
    ui.pill.deleteLater()
    ui.dock.deleteLater()
    ui.deleteLater()
    app.processEvents()


def test_island_shows_while_dictating_then_hides(app, ini, monkeypatch):
    monkeypatch.setattr(app_window, "ISLAND_LINGER_MS", 80)
    ui = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    try:
        ui.set_view("focus")
        _state(ui, "ready")
        ui.show()                                   # explicit show peeks the island...
        assert ui.pill.isVisible()
        assert _hidden(ui)                          # ...then idle hides it
        assert ui.isVisible()                       # the app itself stays "shown"

        _state(ui, "listening")
        assert ui.pill.isVisible()
        _text(ui, "olá mun", final=False)
        assert ui.pill.sentence.isVisible()         # live partial text replaces the hint

        _state(ui, "processing")
        _text(ui, "Olá mundo.", final=True)
        _state(ui, "ready")
        QtTest.QTest.qWait(20)
        assert ui.pill.isVisible()                  # result lingers
        assert _hidden(ui)
        assert ui.pill.hint.isVisibleTo(ui.pill)     # next dictation starts clean

        ui.hide()
        assert _hidden(ui)
        _state(ui, "loading")
        assert not ui.pill.isVisible()              # hidden: loading alone never brings it back
        _state(ui, "listening")
        assert ui.pill.isVisible()                  # ...but a hotkey that opens the mic must show it
        assert not ui.isVisible()
        ui.hide()
        QtTest.QTest.qWait(300)
        assert ui.pill.isVisible()                  # hiding while the mic is on keeps the pill up
        _state(ui, "ready")
        assert _hidden(ui)                          # and it goes away with the dictation
    finally:
        _dispose_ui(ui, app)


def test_meeting_mode_keeps_full_conversation_open_until_clear(app, ini):
    ui = app_window.PremiumUI(
        SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"),
        app_cfg=SimpleNamespace(ui=SimpleNamespace(meeting_mode=False)),
    )
    try:
        ui._toggle_meeting_mode(True)
        assert ui.view == "docked"
        assert ui.isVisible() and ui.dock.isVisible()
        assert ui.dock.history.retain_until_clear

        ui.on_transcript(SimpleNamespace(utterance_id=1, text="Primeiro trecho.", is_final=True))
        ui.on_transcript(SimpleNamespace(utterance_id=2, text="Segundo trecho.", is_final=True))
        _state(ui, "ready")
        assert ui.dock.history.finals == ["Primeiro trecho.", "Segundo trecho."]
        assert ui.dock.isVisible()

        ui.clear()
        assert ui.dock.history.finals == []
        assert ui.dock.isVisible()
        ui._toggle_meeting_mode(False)
        assert ui.view == "focus"
        assert not ui.dock.history.retain_until_clear
    finally:
        _dispose_ui(ui, app)


def test_repeated_correction_replaces_original_card_and_undo_restores_both(app, ini):
    ui = app_window.PremiumUI(
        SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"),
        app_cfg=SimpleNamespace(ui=SimpleNamespace(meeting_mode=True)),
    )
    match = SimpleNamespace(
        previous_utterance_id=1, previous_created_at=101.0,
        previous_text="Ana: Move the meeting to Tuesday.",
        previous_span_start=0, previous_span_end=len("Ana: Move the meeting to Tuesday."),
        corrected_text="Ana: Move the meeting to Wednesday.", source="loopback", speaker="Ana", timestamp=102.0,
        current_utterance_id=2, current_created_at=102.0,
        current_text="Move the meeting to Wednesday.",
        current_span_start=0, current_span_end=30, current_residual_text="",
    )
    old = "Ana: Move the meeting to Tuesday."
    repeated = "Ana: Move the meeting to Wednesday."
    try:
        ui.on_transcript(SimpleNamespace(utterance_id=1, text=old, is_final=True, created_at=101.0))
        ui.on_correction_applied(match)
        ui.on_transcript(SimpleNamespace(utterance_id=2, text=repeated, is_final=True, created_at=102.0))
        assert ui.dock.history.finals == [repeated]
        assert ui.pill.sentence._finals == [repeated]

        undone: list[object] = []
        ui.requestCorrectionUndo.connect(undone.append)
        ui.dock.history._cards[0].btn_undo.click()
        assert undone == [match]
        ui.on_correction_undone(match)
        assert ui.dock.history.finals == [old, repeated]
        assert ui.pill.sentence._finals == [old, repeated]
    finally:
        _dispose_ui(ui, app)


def test_repeated_correction_keeps_current_residual_as_its_own_card(app, ini):
    ui = app_window.PremiumUI(
        SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"),
        app_cfg=SimpleNamespace(ui=SimpleNamespace(meeting_mode=False)),
    )
    match = SimpleNamespace(
        previous_utterance_id=11, previous_created_at=201.0,
        previous_text="Ana: Please send the file Monday.", previous_span_start=0,
        previous_span_end=len("Ana: Please send the file Monday."),
        corrected_text="Ana: Please send the file Tuesday.", source="loopback", speaker="Ana",
        timestamp=202.0, current_utterance_id=12, current_created_at=202.0,
        current_text="Ana: Please send the file Tuesday, and copy Ana.",
        current_span_start=0, current_span_end=len("Ana: Please send the file Tuesday."),
        current_residual_text="and copy Ana.",
    )
    try:
        ui.on_transcript(SimpleNamespace(utterance_id=11, text=match.previous_text,
                                         is_final=True, created_at=201.0))
        ui.on_correction_applied(match)
        ui.on_transcript(SimpleNamespace(utterance_id=12, text=match.current_text,
                                         is_final=True, created_at=202.0))
        assert ui.dock.history.finals == [
            "Ana: Please send the file Tuesday.", "Ana: and copy Ana."
        ]
        ui.on_correction_undone(match)
        assert ui.dock.history.finals == [match.previous_text, match.current_text]
        assert ui.pill.sentence._finals == [match.previous_text, match.current_text]
    finally:
        _dispose_ui(ui, app)


def test_classic_overlay_exposes_keyboard_accessible_correction_undo(app, ini, monkeypatch):
    monkeypatch.setattr(classic_overlay, "QSettings", ini)
    ui = classic_overlay.OverlayGUI(SimpleNamespace(
        opacity=0.92, font_family="Segoe UI", font_size=13, start_mode="overlay", max_lines=6
    ))
    match = SimpleNamespace(
        previous_utterance_id=1, previous_created_at=301.0,
        previous_text="We should meet at the station tomorrow morning.",
        previous_span_start=0, previous_span_end=len("We should meet at the station tomorrow morning."),
        corrected_text="We should meet at the station tomorrow evening.",
        current_utterance_id=2, current_created_at=302.0,
        current_text="We should meet at the station tomorrow evening.",
        current_span_start=0, current_span_end=len("We should meet at the station tomorrow evening."),
        current_residual_text="", speaker="You",
    )
    try:
        ui.on_transcript(SimpleNamespace(utterance_id=1, text=match.previous_text,
                                         is_final=True, created_at=301.0))
        ui.on_correction_applied(match)
        assert not ui._undo_correction.isHidden()
        assert ui._undo_correction.focusPolicy() == QtCore.Qt.FocusPolicy.TabFocus
        undone: list[object] = []
        ui.requestCorrectionUndo.connect(undone.append)
        ui._undo_correction.click()
        assert undone == [match]
    finally:
        ui.close()
        app.processEvents()


def test_persisted_meeting_mode_starts_in_full_view(app, ini):
    ini().setValue("view", "focus")
    ui = app_window.PremiumUI(
        SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"),
        app_cfg=SimpleNamespace(ui=SimpleNamespace(meeting_mode=True)),
    )
    try:
        assert ui.view == "docked"
        assert ui.dock.history.retain_until_clear
        assert ini().value("meeting/previous_view") == "focus"
        ui.show()
        assert ui.dock.isVisible()
        ui._toggle_meeting_mode(False)
        assert ui.view == "focus"
    finally:
        _dispose_ui(ui, app)


def test_visibility_hotkey_restores_timed_out_pill(app, ini, monkeypatch):
    monkeypatch.setattr(app_window, "ISLAND_LINGER_MS", 60)
    ui = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    try:
        ui.set_view("focus")
        _state(ui, "ready")
        ui.show()
        assert _hidden(ui)
        assert ui.isVisible()

        ui.toggle_visibility()
        assert ui.isVisible()
        assert ui.pill.isVisible()

        ui.setVisible(False)
        ui.toggle_visibility()
        assert ui.isVisible()
        assert ui.pill.isVisible()
    finally:
        ui.pill.deleteLater()
        ui.dock.deleteLater()
        app.processEvents()


def test_island_width_persists_clamped_and_stays_top_centre(app, ini):
    ini().setValue("island/position", "bottom-right")       # old saved preset: ignored
    pill = FocusPill(ini())
    assert pill.glass_width == ISLAND_DEFAULT_W
    pill.set_island_width(10_000)
    assert pill.glass_width == ISLAND_MAX_W
    pill.set_island_width(10)
    assert pill.glass_width == ISLAND_MIN_W
    assert not pill.state_label.isVisibleTo(pill)           # narrow: the dot tells the state
    pill.set_island_width(600)
    pill.deleteLater()
    again = FocusPill(ini())
    try:
        assert again.glass_width == 600
        area = QtCore.QRect(0, 0, 1000, 800)
        assert island_origin(area, 400) == QtCore.QPoint(300, 8)
        centre = again.geometry().center().x()
        screen = QtGui.QGuiApplication.primaryScreen().availableGeometry()
        assert abs(centre - screen.center().x()) <= 1 and again.y() == screen.top() + 8
        again.reset_island_width()
        assert again.glass_width == ISLAND_DEFAULT_W
        assert ini().value("island/width") is None
    finally:
        again.deleteLater()
        app.processEvents()


def test_island_position_persists_and_uses_vertical_layout_on_sides(app, ini):
    pill = FocusPill(ini())
    area = QtGui.QGuiApplication.primaryScreen().availableGeometry()
    try:
        pill.set_position("bottom")
        expected = island_position_origin(area, pill.width(), pill.height(), "bottom")
        assert pill.pos() == expected
        assert not pill._vertical

        pill.set_position("left")
        assert pill._vertical
        assert pill.width() == FocusPill.VERTICAL_WIDTH
        assert pill.pos() == island_position_origin(area, pill.width(), pill.height(), "left")
        assert ini().value("island/position") == "left"
        assert not pill.hint.isHidden()
        assert pill.btn_listen.parentWidget() is pill._actions_row
        assert pill.btn_dock.parentWidget() is pill._actions_row
        assert pill.btn_hide.parentWidget() is pill._actions_row

        pill.set_position("right")
        assert pill.pos() == island_position_origin(area, pill.width(), pill.height(), "right")
        again = FocusPill(ini())
        try:
            assert again._position == "right"
            assert again._vertical
            again.set_position("bottom")
            assert not again._vertical
            assert again.width() == again.glass_width + 2 * SHADOW
            assert again.height() == again.PEEK + again.HEIGHT + 2 * SHADOW + 2
        finally:
            again.deleteLater()
    finally:
        pill.deleteLater()
        app.processEvents()


def test_side_pill_keeps_actions_inside_the_glass_in_every_state(app, ini):
    pill = FocusPill(ini())
    try:
        pill.set_position("left")
        pill.show()
        for key, text in (("loading", False), ("ready", False), ("listening", True),
                          ("processing", True), ("ready", False), ("error", False)):
            pill.apply_state(key, label=key, progress=0.5 if key == "loading" else None)
            pill.set_has_text(text)
            app.processEvents()
            pill._row.activate()
            glass = pill.panel.glass_rect()
            for btn in (pill.btn_listen, pill.btn_dock, pill.btn_hide):
                bottom = btn.mapTo(pill.panel, QtCore.QPoint(0, btn.height())).y()
                assert bottom <= glass.bottom() - 8, (key, btn.objectName(), bottom, glass.bottom())
    finally:
        pill.deleteLater()
        app.processEvents()


def test_settings_position_previews_reverts_and_saves(app, ini):
    ui = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    dialog = app_window.SettingsDialog(ui.preferences, has_gpu=False)
    dialog.previewChanged.connect(ui._on_preview)
    try:
        dialog.island_position.setCurrentIndex(dialog.island_position.findData("left"))
        assert ui.pill._position == "left"
        dialog.reject()
        assert ui.pill._position == "top"
        assert ini().value("island/position") is None

        ui._on_settings_saved({"island_position": "right"})
        assert ui.pill._position == "right"
        assert ini().value("island/position") == "right"
    finally:
        dialog.deleteLater()
        ui.pill.deleteLater()
        ui.dock.deleteLater()
        app.processEvents()


def test_pill_position_is_available_from_shared_and_quick_menus(app, ini):
    ui = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    try:
        assert ui.pill_position_menu.title() == "Posição da pílula"
        assert ui._pill_position_actions["top"].isChecked()
        assert ui._quick_pill_position_actions["top"].isChecked()

        ui._pill_position_actions["left"].trigger()

        assert ui.pill._position == "left"
        assert ui._prefs["island_position"] == "left"
        assert ini().value("island/position") == "left"
        assert ui._quick_pill_position_actions["left"].isChecked()
        assert ui._quick_anchor_actions[ui.dock.anchor].isChecked()

        ui._popup_position_menu(QtCore.QPoint(0, 0))
        try:
            assert ui._quick_positions_menu.isVisible()
            labels = [action.text() for action in ui._quick_positions_menu.actions()]
            assert "Posição da visão completa" in labels
            assert "Posição da pílula" in labels
            assert any(action.isChecked() for action in ui._quick_pill_position_actions.values())
        finally:
            ui._quick_positions_menu.hide()
    finally:
        _dispose_ui(ui, app)


def test_island_does_not_hide_while_mouse_is_held_over_it(app, ini, monkeypatch):
    monkeypatch.setattr(app_window, "ISLAND_LINGER_MS", 60)
    ui = app_window.PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    try:
        monkeypatch.setattr(ui, "_mouse_held_over_pill", lambda: True)
        ui.set_view("focus")
        _state(ui, "ready")
        ui.show()
        QtTest.QTest.qWait(180)
        assert ui.pill.isVisible()

        monkeypatch.setattr(ui, "_mouse_held_over_pill", lambda: False)
        assert _hidden(ui)
    finally:
        ui.pill.deleteLater()
        ui.dock.deleteLater()
        app.processEvents()


def test_island_edge_drag_resizes_symmetrically(app, ini):
    pill = FocusPill(ini())
    try:
        right = pill._grips[1]
        press = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseButtonPress, QtCore.QPointF(2, 2),
                                  QtCore.QPointF(500, 100), QtCore.Qt.MouseButton.LeftButton,
                                  QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
        move = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseMove, QtCore.QPointF(2, 2),
                                 QtCore.QPointF(540, 100), QtCore.Qt.MouseButton.NoButton,
                                 QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
        release = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseButtonRelease, QtCore.QPointF(2, 2),
                                    QtCore.QPointF(540, 100), QtCore.Qt.MouseButton.LeftButton,
                                    QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier)
        right.mousePressEvent(press)
        right.mouseMoveEvent(move)
        assert pill.glass_width == ISLAND_DEFAULT_W + 80    # edge moved 40 px: width grows by 2x
        right.mouseReleaseEvent(release)
        assert int(ini().value("island/width")) == ISLAND_DEFAULT_W + 80
    finally:
        pill.deleteLater()
        app.processEvents()
