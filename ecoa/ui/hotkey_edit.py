"""
Hotkey recorder field for Settings.

Click the field, press the combo (Ctrl+Alt+E ...) and it is captured in pynput syntax
(``"<ctrl>+<alt>+e"``) - the format stored in ``config.json`` (``HotkeyConfig``). Esc
cancels, Backspace/Delete restores the default. Keys are read from Qt's layout-independent
key codes, so AltGr / dead keys do not corrupt the result.
"""
from __future__ import annotations

from typing import Any

from ecoa.infrastructure.hotkeys import format_combo

from .ui_components import QT_AVAILABLE, guarded, require_qt

if QT_AVAILABLE:
    from PyQt6.QtCore import Qt, pyqtSignal
    from PyQt6.QtWidgets import QPushButton
else:  # pragma: no cover
    class QPushButton:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


def _special_keys() -> dict[int, str]:
    k = Qt.Key
    table = {
        k.Key_Space: "<space>", k.Key_Return: "<enter>", k.Key_Enter: "<enter>", k.Key_Tab: "<tab>",
        k.Key_Up: "<up>", k.Key_Down: "<down>", k.Key_Left: "<left>", k.Key_Right: "<right>",
        k.Key_Home: "<home>", k.Key_End: "<end>", k.Key_PageUp: "<page_up>",
        k.Key_PageDown: "<page_down>", k.Key_Insert: "<insert>",
    }
    for n in range(1, 25):
        table[getattr(k, f"Key_F{n}")] = f"<f{n}>"
    return {int(v.value if hasattr(v, "value") else v): s for v, s in table.items()}


_MODIFIER_KEYS = {int(k) for k in (Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Shift, Qt.Key.Key_Meta,
                                   Qt.Key.Key_AltGr, Qt.Key.Key_CapsLock)} if QT_AVAILABLE else set()


def qt_event_to_combo(modifiers: Any, key: int) -> str | None:
    """Qt key event -> pynput combo, or None while only modifiers are held."""
    mods = []
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        mods.append("<ctrl>")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        mods.append("<alt>")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        mods.append("<shift>")
    if modifiers & Qt.KeyboardModifier.MetaModifier:
        mods.append("<cmd>")
    special = _special_keys()
    if key in special:
        name = special[key]
    elif Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        name = chr(key).lower()
    elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        name = chr(key)
    elif 0x21 <= key <= 0x7E:
        name = chr(key).lower()
    else:
        return None                      # modifier alone, or a non-printable key we do not support
    return "+".join(mods + [name])


class HotkeyField(QPushButton):
    """A button that shows a combo and records a new one when clicked."""

    changed = pyqtSignal(str)            # new combo (pynput syntax)
    recordingChanged = pyqtSignal(bool)

    def __init__(self, combo: str, default: str, parent: Any = None) -> None:
        require_qt()
        super().__init__(parent)
        self._combo = combo or default
        self._default = default
        self._recording = False
        self.setProperty("role", "hotkey")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(176)
        self.clicked.connect(lambda *_: self.start_recording())
        self._refresh()

    @property
    def combo(self) -> str:
        return self._combo

    def set_combo(self, combo: str) -> None:
        self._combo = combo
        self._refresh()

    def _refresh(self) -> None:
        if self._recording:
            self.setText("Pressione o atalho…")
        else:
            self.setText(format_combo(self._combo).replace("+", " + ") or "—")
        self.setProperty("recording", "true" if self._recording else "false")
        st = self.style()
        st.unpolish(self)
        st.polish(self)
        self.setAccessibleName(f"Atalho: {self.text()}")

    def start_recording(self) -> None:
        if self._recording:
            return
        self._recording = True
        self.grabKeyboard()
        self._refresh()
        self.recordingChanged.emit(True)

    def stop_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        self.releaseKeyboard()
        self._refresh()
        self.recordingChanged.emit(False)

    @guarded
    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if not self._recording:
            super().keyPressEvent(event)
            return
        key = int(event.key())
        if key == int(Qt.Key.Key_Escape):
            self.stop_recording()
        elif key in (int(Qt.Key.Key_Backspace), int(Qt.Key.Key_Delete)):
            self._combo = self._default
            self.stop_recording()
            self.changed.emit(self._combo)
        else:
            combo = qt_event_to_combo(event.modifiers(), key)
            if combo is not None:
                self._combo = combo
                self.stop_recording()
                self.changed.emit(combo)
            elif key not in _MODIFIER_KEYS:      # not a bare modifier: say why nothing happened
                self.setText("Tecla não suportada — tente outra")
        event.accept()

    @guarded
    def focusOutEvent(self, event: Any) -> None:  # noqa: N802
        self.stop_recording()
        super().focusOutEvent(event)
