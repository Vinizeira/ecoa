"""Changing a shortcut in Settings: record -> validate -> save -> live reload of the listener.

Offscreen Qt, a fake pynput Listener (no OS keyboard hook is ever installed) and a stubbed
orchestrator: no real key is read or sent, no window is shown, no settings are touched.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

pytest.importorskip("PyQt6.QtWidgets")
pytest.importorskip("pynput")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
from pynput import keyboard as kb  # noqa: E402

import ecoa.infrastructure.hotkeys as hk  # noqa: E402
from ecoa.application.settings import AppConfig, HotkeyConfig  # noqa: E402
from ecoa.runtime.orchestrator import Orchestrator  # noqa: E402
from ecoa.ui.hotkey_edit import HotkeyField  # noqa: E402
from ecoa.ui.settings_dialog import HOTKEY_FIELDS, SettingsDialog  # noqa: E402

CTRL, ALT = Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.AltModifier
FIELDS = [k for k, _l, _d in HOTKEY_FIELDS]
NEW = {"push_to_talk": (Qt.Key.Key_P, "<ctrl>+<alt>+p"), "toggle_listen": (Qt.Key.Key_F7, "<ctrl>+<alt>+<f7>"),
       "toggle_mode": (Qt.Key.Key_9, "<ctrl>+<alt>+9"), "toggle_visibility": (Qt.Key.Key_K, "<ctrl>+<alt>+k"), "read_aloud": (Qt.Key.Key_8, "<ctrl>+<alt>+8")}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakeListener:
    def __init__(self, on_press, on_release):
        self.daemon = False

    def start(self): ...
    def stop(self): ...
    def canonical(self, key): return key


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(hk._kb, "Listener", FakeListener)
    monkeypatch.setattr(hk, "DEBOUNCE_S", 0)
    cfg = HotkeyConfig()
    m = hk.HotkeyManager(cfg)
    m.fired = []
    for a in hk.ACTIONS:
        m.on(a, lambda a=a: m.fired.append(a))
    m.start()
    return m


def press(m, combo, release=True):
    keys = [m._canonical(k) for k in kb.HotKey.parse(combo)]
    for k in keys:
        m._on_press(k)
    if release:
        for k in keys:
            m._on_release(k)
    m.wait_idle()


def record(field, key, mods=CTRL | ALT):
    field.start_recording()
    QTest.keyClick(field, key, mods)


# ---------------------------------------------------------------- recorder + dialog
@pytest.mark.parametrize("name", FIELDS)
def test_each_hotkey_can_be_changed_and_saved(app, name):
    dlg = SettingsDialog({}, None, has_gpu=False)
    saved, recording = [], []
    dlg.saved.connect(saved.append)
    dlg.hotkeyRecording.connect(recording.append)
    key, combo = NEW[name]
    record(dlg._hotkey_fields[name], key)
    assert recording == [True, False]                       # listener muted, then un-muted
    assert dlg.hotkey_values()[name] == combo
    assert dlg._validate() is None and dlg.btn_save.isEnabled()
    dlg._save()
    assert saved and saved[0][name] == combo


def test_single_key_hotkey_can_be_recorded_and_saved(app):
    dlg = SettingsDialog({}, None, has_gpu=False)
    record(dlg._hotkey_fields["toggle_visibility"], Qt.Key.Key_F8, Qt.KeyboardModifier.NoModifier)
    assert dlg.hotkey_values()["toggle_visibility"] == "<f8>"
    assert dlg._validate() is None and dlg.btn_save.isEnabled()
    assert "enquanto você digita" in dlg._hotkey_notes["toggle_visibility"].text()


@pytest.mark.parametrize("key,combo", [
    (Qt.Key.Key_Comma, ","),
    (Qt.Key.Key_Plus, "+"),
])
def test_punctuation_key_can_be_recorded(app, key, combo):
    dlg = SettingsDialog({}, None, has_gpu=False)
    record(dlg._hotkey_fields["toggle_visibility"], key, Qt.KeyboardModifier.NoModifier)
    assert dlg.hotkey_values()["toggle_visibility"] == combo
    assert dlg._validate() is None


def test_unsupported_key_says_so_and_keeps_recording(app):
    f = HotkeyField("<ctrl>+<alt>+e", "<ctrl>+<alt>+e")
    f.start_recording()
    QTest.keyClick(f, Qt.Key.Key_unknown)
    assert f._recording and "não suportada" in f.text()
    QTest.keyClick(f, Qt.Key.Key_Control)                    # a bare modifier is not an error
    QTest.keyClick(f, Qt.Key.Key_J, CTRL | ALT)
    assert not f._recording and f.combo == "<ctrl>+<alt>+j"


@pytest.mark.parametrize("key,mods,msg", [
    (Qt.Key.Key_L, CTRL | ALT, "já é usado"),                 # same as "Começar / pausar a ouvir"
    (Qt.Key.Key_Space, CTRL | ALT, "já é usado"),             # same as push-to-talk
    (Qt.Key.Key_E, Qt.KeyboardModifier.ShiftModifier, "Shift"),
    (Qt.Key.Key_F4, ALT, "reservado"),
])
def test_invalid_or_conflicting_combo_shows_a_message_and_blocks_save(app, key, mods, msg):
    dlg = SettingsDialog({}, None, has_gpu=False)
    record(dlg._hotkey_fields["toggle_visibility"], key, mods)
    assert msg in dlg.error_label.text()
    assert not dlg.btn_save.isEnabled()
    saved = []
    dlg.saved.connect(saved.append)
    dlg._save()
    assert not saved                                          # nothing is applied


# ---------------------------------------------------------------- global listener
def test_reload_registers_new_combo_and_releases_old(manager):
    press(manager, "<ctrl>+<alt>+e")
    assert manager.fired == ["toggle_visibility"]
    time.sleep(0)                                             # debounce is 0 in this fixture
    manager.cfg.toggle_visibility = "<ctrl>+<alt>+k"
    manager.reload()
    manager.fired.clear()
    press(manager, "<ctrl>+<alt>+e")
    assert manager.fired == []                                # old combo is gone
    press(manager, "<ctrl>+<alt>+k")
    assert manager.fired == ["toggle_visibility"]


def test_single_key_hotkey_triggers_global_action(manager):
    manager.cfg.toggle_visibility = "<f8>"
    manager.reload()
    press(manager, "<f8>")
    assert manager.fired == ["toggle_visibility"]


def test_reload_while_push_to_talk_is_held_releases_it(manager):
    press(manager, "<ctrl>+<alt>+<space>", release=False)
    manager.cfg.push_to_talk = "<ctrl>+<alt>+p"
    manager.reload()
    manager.wait_idle()
    assert manager.fired == ["ptt_press", "ptt_release"]
    manager.fired.clear()
    press(manager, "<ctrl>+<alt>+p")
    assert manager.fired == ["ptt_press", "ptt_release"]


def test_paused_listener_ignores_keys_while_recording(manager):
    manager.pause(True)
    for combo in ("<ctrl>+<alt>+e", "<ctrl>+<alt>+l", "<ctrl>+<alt>+<space>"):
        press(manager, combo)
    assert manager.fired == []                                # recording cannot trigger actions
    manager.pause(False)
    press(manager, "<ctrl>+<alt>+e")
    assert manager.fired == ["toggle_visibility"]


def test_pausing_while_push_to_talk_is_held_releases_it(manager):
    press(manager, "<ctrl>+<alt>+<space>", release=False)
    manager.pause(True)
    manager.wait_idle()
    assert manager.fired == ["ptt_press", "ptt_release"]


def test_slow_action_does_not_block_the_keyboard_hook(manager):
    # Windows drops keys (and finally the hook) when a hook callback is slow: opening the
    # mic must not run on the pynput thread.
    gate = threading.Event()
    manager.on("toggle_listen", gate.wait)
    keys = [manager._canonical(k) for k in kb.HotKey.parse("<ctrl>+<alt>+l")]
    started = time.monotonic()
    for k in keys:
        manager._on_press(k)
    for k in keys:
        manager._on_release(k)
    assert time.monotonic() - started < 0.5
    gate.set()
    manager.wait_idle()
    assert manager.fired == ["toggle_listen"]


# ---------------------------------------------------------------- orchestrator
def test_apply_settings_saves_and_reloads_hotkeys():
    calls = SimpleNamespace(saved=0, reloaded=0, toasts=[])
    cfg = AppConfig()
    o = Orchestrator.__new__(Orchestrator)
    o.cfg = cfg
    o.config_writer = SimpleNamespace(save=lambda c: setattr(calls, "saved", calls.saved + 1))
    o.hotkeys = SimpleNamespace(reload=lambda: setattr(calls, "reloaded", calls.reloaded + 1))
    o.bridge = SimpleNamespace(toast=SimpleNamespace(emit=lambda *a: calls.toasts.append(a)))
    o._apply_text_prefs = lambda prefs: False
    o._listening = False
    o.apply_settings({"toggle_visibility": "<ctrl>+<alt>+k", "push_to_talk": cfg.hotkeys.push_to_talk})
    assert cfg.hotkeys.toggle_visibility == "<ctrl>+<alt>+k"
    assert (calls.saved, calls.reloaded) == (1, 1)
    assert calls.toasts[-1][1] == "success"
