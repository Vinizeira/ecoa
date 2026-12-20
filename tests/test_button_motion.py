"""Button motion: spring math (pure) and an offscreen press/release smoke check."""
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
    xs = _run(0.96, 1.0, SPRING_RELEASE, 600)
    assert 1.002 < max(xs) < 1.006                         # light overshoot: 5-15 % of the travel
    settle = next(i for i, x in enumerate(xs) if all(abs(y - 1.0) < 5e-4 for y in xs[i:]))
    assert 0.18 < settle * DT < 0.26                       # ~225 ms; with the ~100 ms squash, ~320 ms total
    assert min(xs[len(xs) // 3:]) > 1.0 - 5e-4             # no visible second bounce
    assert abs(xs[-1] - 1.0) < 1e-4                        # no lingering wobble


def test_press_squash_is_quick_and_never_overshoots():
    xs = _run(1.0, 0.96, SPRING_PRESS, 300)
    assert min(xs) >= 0.96 - 1e-6
    assert abs(xs[int(0.12 / DT)] - 0.96) < 0.004          # ~90 % there by 120 ms


def test_retarget_keeps_velocity():
    x, v = 1.0, 0.0
    for _ in range(3):
        x, v = spring_step(x, v, 0.96, *SPRING_PRESS, DT)
    x2, _ = spring_step(x, v, 1.0, *SPRING_RELEASE, DT)
    assert abs(x2 - x) < 0.002                             # release continues from here: no jump


def test_press_release_smoke_offscreen(app, monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    QtCore = pytest.importorskip("PyQt6.QtCore")
    QtTest = pytest.importorskip("PyQt6.QtTest")
    from ecoa.ui.settings_dialog import SettingsDialog

    monkeypatch.setattr(uc, "reduced_motion", lambda: False)
    monkeypatch.setattr(uc, "_installer", None)
    uc.install_button_motion(app)
    try:
        dlg = SettingsDialog({}, None, has_gpu=False)
        dlg.show()
        app.processEvents()
        buttons = [b for b in dlg.findChildren(QtWidgets.QPushButton) if b.isVisible() and b.isEnabled()]
        assert buttons and all(isinstance(b.graphicsEffect(), uc._MotionEffect) for b in buttons)
        btn = buttons[0]
        size = btn.size()
        motion = btn.findChild(uc.ButtonMotion)
        QtTest.QTest.mousePress(btn, QtCore.Qt.MouseButton.LeftButton)
        QtTest.QTest.qWait(120)
        assert motion._spring.value < 0.975
        QtTest.QTest.mouseRelease(btn, QtCore.Qt.MouseButton.LeftButton)
        QtTest.QTest.qWait(500)
        assert motion._spring.value == 1.0 and btn.size() == size
        dlg.grab()                                         # paint path through the effect
        btn.setEnabled(False)
        assert not btn.graphicsEffect().isEnabled()
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
    finally:
        app.removeEventFilter(uc._installer)
