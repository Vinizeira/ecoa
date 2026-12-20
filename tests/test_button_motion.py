"""Button motion: spring math (pure) and offscreen press/release checks of the one press model."""
from __future__ import annotations

import pytest

from ecoa.ui import ui_components as uc
from ecoa.ui.ui_components import SPRING_PRESS, SPRING_RELEASE, spring_step

DT = 0.004    # Spring integrates in 4 ms substeps


def _run(x: float, target: float, params: tuple[float, float], ms: int) -> list[float]:
    v, out = 0.0, []
    for _ in range(int(ms / 1000 / DT)):
        x, v = spring_step(x, v, target, *params, DT)
        out.append(x)
    return out


def test_release_springs_back_with_light_overshoot_and_settles():
    xs = _run(1.0, 0.0, SPRING_RELEASE, 600)               # press progress: 1 = pressed, 0 = rest
    assert 0.02 < -min(xs) < 0.06                          # bounce 0.3 at most: ~4 % of the travel
    settle = next(i for i, x in enumerate(xs) if all(abs(y) < 0.02 for y in xs[i:]))
    assert 0.15 < settle * DT <= 0.22                      # ~200 ms: release stays snappy
    assert max(xs[len(xs) // 3:]) < 0.02                   # no visible second bounce
    assert abs(xs[-1]) < 1e-4                              # no lingering wobble


def test_press_is_quick_and_never_overshoots():
    xs = _run(0.0, 1.0, SPRING_PRESS, 300)
    assert max(xs) <= 1.0 + 1e-6
    assert xs[int(0.12 / DT)] > 0.9                        # ~90 % there by 120 ms


def test_retarget_keeps_velocity():
    x, v = 0.0, 0.0
    for _ in range(3):
        x, v = spring_step(x, v, 1.0, *SPRING_PRESS, DT)
    x2, _ = spring_step(x, v, 0.0, *SPRING_RELEASE, DT)
    assert abs(x2 - x) < 0.05                              # release continues from here: no jump


@pytest.fixture
def panel(app, monkeypatch):
    """A styled panel with ButtonMotion installed; ``add(**props)`` makes a shown button."""
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from ecoa.ui.theme import Theme, build_stylesheet

    monkeypatch.setattr(uc, "reduced_motion", lambda: False)
    monkeypatch.setattr(uc, "_installer", None)
    uc.install_button_motion(app)
    root = QtWidgets.QWidget()
    root.setStyleSheet(build_stylesheet(Theme("dark")))
    lay = QtWidgets.QVBoxLayout(root)

    def add(text="Salvar", checked=None, **props):
        b = QtWidgets.QPushButton(text)
        for k, v in props.items():
            b.setProperty(k, v)
        if checked is not None:
            b.setCheckable(True)
            b.setChecked(checked)
        lay.addWidget(b)
        root.show()
        app.processEvents()
        return b, b.findChild(uc.ButtonMotion)

    yield add
    root.close()
    root.deleteLater()
    app.processEvents()
    app.removeEventFilter(uc._installer)


def _press(btn, ms=150):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    QTest.mousePress(btn, Qt.MouseButton.LeftButton)
    QTest.qWait(ms)


def _release(btn, ms=400):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    QTest.mouseRelease(btn, Qt.MouseButton.LeftButton)
    QTest.qWait(ms)


@pytest.mark.parametrize("props, travel", [({}, 2.0), ({"variant": "primary"}, 3.0),
                                           ({"role": "chip"}, 2.0), ({"role": "hotkey"}, 2.0)])
def test_lipped_button_sinks_into_its_lip_and_springs_back(panel, caplog, props, travel):
    btn, motion = panel(**props)
    geo = btn.geometry()
    _press(btn)
    assert motion._fx.sink == travel and motion._fx.scale == 1.0     # lip 3/4 px -> 1 px, no squash
    assert btn.graphicsEffect().isEnabled() and btn.geometry() == geo
    btn.window().grab()                                              # paints the sunk face
    _release(btn)
    assert motion._spring.value == 0.0 and motion._fx.sink == 0.0
    assert not btn.graphicsEffect().isEnabled() and not motion._spring._timer.isActive()
    assert btn.geometry() == geo
    assert "draw failed" not in caplog.text


def test_lipless_ghost_squashes_and_flat_roles_do_not_move(panel):
    ghost, gm = panel(variant="ghost")
    _press(ghost)
    assert gm._fx.sink == 0.0 and abs(gm._fx.scale - 0.97) < 0.003
    _release(ghost)
    assert gm._fx.scale == 1.0 and not ghost.graphicsEffect().isEnabled()
    for props in ({"role": "segment"}, {"role": "nav"}, {"role": "swatch"}, {"role": "section-header"},
                  {"role": "copy"}):
        b, m = panel(checked=False if props["role"] in ("segment", "nav") else None, **props)
        _press(b, 60)
        assert not b.graphicsEffect().isEnabled(), props
        _release(b, 30)
    seg, sm = panel(checked=True, role="segment")                    # checked: it has a lip now
    _press(seg)
    assert sm._fx.sink == 2.0
    _release(seg)


def test_keyboard_press_does_not_spring(panel):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    btn, motion = panel()
    QTest.keyPress(btn, Qt.Key.Key_Space)
    QTest.qWait(60)
    assert btn.isDown() and motion._spring.target == 0.0 and not btn.graphicsEffect().isEnabled()
    QTest.keyRelease(btn, Qt.Key.Key_Space)


def test_reduced_motion_snaps_the_lip(panel, monkeypatch):
    btn, motion = panel()
    ghost, gm = panel(variant="ghost")
    monkeypatch.setattr(uc, "reduced_motion", lambda: True)
    _press(btn, 0)
    assert motion._fx.sink == 2.0 and not motion._spring._timer.isActive()
    _release(btn, 0)
    assert motion._fx.sink == 0.0
    _press(ghost, 0)
    assert not ghost.graphicsEffect().isEnabled()                     # no squash under reduced motion
    _release(ghost, 0)


def test_hidden_or_disabled_mid_press_resets(panel):
    btn, motion = panel()
    _press(btn)
    btn.hide()
    assert motion._spring.value == 0.0 and not btn.graphicsEffect().isEnabled()
    btn.show()
    _release(btn, 0)
    _press(btn)
    btn.setEnabled(False)
    assert motion._fx.sink == 0.0 and not btn.graphicsEffect().isEnabled()


def test_focus_ring_is_keyboard_only(panel, app):
    from PyQt6.QtCore import Qt
    from ecoa.ui.hotkey_edit import HotkeyField
    btn, _ = panel()
    assert btn.focusPolicy() == Qt.FocusPolicy.TabFocus              # clicks leave no ring
    hk = HotkeyField("ctrl+alt+space", "ctrl+alt+space")
    hk.show()
    app.processEvents()
    assert hk.focusPolicy() == Qt.FocusPolicy.StrongFocus            # records on click
    hk.close()


def test_toggle_switch_snaps_under_reduced_motion(app, monkeypatch):
    from ecoa.ui import settings_dialog
    monkeypatch.setattr(settings_dialog, "reduced_motion", lambda: True)
    sw = settings_dialog.ToggleSwitch(False)
    sw.setChecked(True)
    assert sw._pos == 1.0 and not sw._anim.state() == sw._anim.State.Running


def test_settings_dialog_smoke_offscreen(app, monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from ecoa.ui.settings_dialog import SettingsDialog

    monkeypatch.setattr(uc, "reduced_motion", lambda: False)
    monkeypatch.setattr(uc, "_installer", None)
    uc.install_button_motion(app)
    try:
        dlg = SettingsDialog({}, None, has_gpu=False)
        dlg.show()
        app.processEvents()
        buttons = [b for b in dlg.findChildren(QtWidgets.QPushButton) if b.isVisible()]
        assert buttons and all(isinstance(b.graphicsEffect(), uc._MotionEffect) for b in buttons)
        dlg.grab()
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
    finally:
        app.removeEventFilter(uc._installer)


ROLE_PROPS = [{}, {"variant": "primary"}, {"variant": "ghost"}, {"role": "chip"},
              {"role": "chip", "tone": "neutral"}, {"role": "segment"}, {"role": "nav"},
              {"role": "copy"}, {"role": "swatch"}, {"role": "hotkey"}]


@pytest.mark.parametrize("props", ROLE_PROPS, ids=lambda p: "-".join(p.values()) or "default")
def test_every_role_keeps_its_box_across_states(panel, app, props):
    from PyQt6.QtCore import Qt
    btn, _ = panel(checked=False, **props)
    btn.window().activateWindow()

    def size():
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        return btn.sizeHint()

    rest = size()
    btn.setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    assert btn.hasFocus() and size() == rest, "focus"
    btn.setDown(True)
    assert size() == rest, "pressed"
    btn.setDown(False)
    btn.setChecked(True)
    assert size() == rest, "checked"
    btn.setEnabled(False)
    assert size() == rest, "disabled"


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_collapsed_lip_reads_on_the_pressed_face(mode):
    from ecoa.ui.settings_dialog import ACCENT_SWATCHES
    from ecoa.ui.theme import Theme, contrast_ratio
    for hx in ACCENT_SWATCHES:
        th = Theme(mode, hx)
        assert contrast_ratio(th.rgba("accent_pressed"), th.rgba("accent_lip")) >= 1.3, hx


def test_settings_dialog_opens_without_a_focus_ring(app, monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from ecoa.ui.settings_dialog import SettingsDialog

    monkeypatch.setattr(uc, "_installer", None)
    uc.install_button_motion(app)
    try:
        dlg = SettingsDialog({}, None, has_gpu=False)
        saved = []
        dlg.btn_save.clicked.disconnect()
        dlg.btn_save.clicked.connect(lambda *_: saved.append(1))
        dlg.show()
        dlg.activateWindow()
        app.processEvents()
        assert app.focusWidget() is not None
        assert not isinstance(app.focusWidget(), QtWidgets.QPushButton)   # no ring until Tab
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Return)
        assert saved == [1]                                                # Enter = default button
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
        assert isinstance(app.focusWidget(), QtWidgets.QPushButton)        # first Tab shows it
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
    finally:
        app.removeEventFilter(uc._installer)


def test_settings_nav_and_section_headers_are_keyboard_reachable(app, monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from ecoa.ui.settings_dialog import SettingsDialog

    monkeypatch.setattr(uc, "_installer", None)
    uc.install_button_motion(app)
    try:
        dlg = SettingsDialog({}, None, has_gpu=False)
        dlg.show()
        dlg.activateWindow()
        app.processEvents()

        def tab():
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
            app.processEvents()
            return app.focusWidget()

        nav = tab()
        assert nav.property("role") == "nav" and nav.isChecked()            # nav before the page
        QTest.keyClick(nav, Qt.Key.Key_Down)
        assert app.focusWidget().property("role") == "nav" and dlg._stack.currentIndex() == 1
        stops = [tab() for _ in range(30)]
        page = dlg._stack.currentWidget()
        names = [getattr(w, "text", lambda: "")() for w in stops]
        first_foot = names.index("Cancelar")
        assert first_foot > 0 and all(page.isAncestorOf(w) or w is page for w in stops[:first_foot])
        assert names[first_foot + 1] == "Salvar"                             # page, then footer
        assert not any(isinstance(w, QtWidgets.QScrollArea) for w in stops)  # no ringless stop

        dlg.show_page("about")
        app.processEvents()
        headers = [b for b in dlg.about_page.findChildren(QtWidgets.QPushButton)
                   if b.property("role") == "section-header"]
        assert headers and all(h.focusPolicy() == Qt.FocusPolicy.TabFocus for h in headers)
        h = headers[0]
        h.setFocus(Qt.FocusReason.TabFocusReason)
        size, was = h.sizeHint(), h.isChecked()
        QTest.keyClick(h, Qt.Key.Key_Space)
        assert h.isChecked() != was and h.sizeHint() == size                # Space toggles, same box
        QTest.keyClick(h, Qt.Key.Key_Return)
        assert h.isChecked() == was                                          # Enter toggles too
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
    finally:
        app.removeEventFilter(uc._installer)
