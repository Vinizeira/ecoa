"""
PremiumUI - façade over the premium windows, drop-in compatible with ``OverlayGUI``.

``main.py`` can swap ``OverlayGUI(cfg.ui)`` for ``PremiumUI(cfg.ui)`` unchanged:

=====================  ==========================================================
OverlayGUI contract    PremiumUI
=====================  ==========================================================
signals                requestToggleListen, requestToggleMode, requestQuit,
                       requestCopyLast, requestClear  (+ requestSettings(dict),
                       viewChanged(str))
on_transcript(ev)      partial -> muted italic provisional text; final -> committed
                       text with the "settle" confirmation animation
on_level(rms)          waveform (dBFS mapping, fast attack / slow release)
on_state(st)           status dot + waveform mode + listen button + tray icon
set_mode(mode)         OVERLAY / TYPING chip
toast(msg, level, ms)  in-window toast (tray balloon for warn/error while hidden)
show / hide / isVisible / setVisible
=====================  ==========================================================

Extra API: ``set_view("focus" | "docked")``, ``toggle_view()``, ``open_settings()``,
``clear()``, ``last_text``. ``requestSettings`` emits
``{"model_size", "language", "opacity", "theme", "accent"}`` when the user saves
(``language`` is ``None`` for auto-detect, matching ``ModelConfig.language``).

Keyboard: ``Ctrl+,`` opens Settings while the docked window is focused; ``Esc``
closes the dialog (reverting the live preview).

Threading: every public method must run on the GUI thread; ``main`` already
connects its worker signals with queued connections. All entry points are
guarded so an exception never reaches the Qt event loop.

Demo: ``py -m ecoa.ui.app_window`` fakes a full session with QTimers.
"""
from __future__ import annotations

import argparse
import logging
import math
import random
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable

from .theme import DEFAULT_ACCENT, MOTION, THEMES, Theme, apply_theme, current_theme, to_hex
from .ui_components import QT_AVAILABLE, guarded, require_qt, svg_icon_image
from .windows import (
    LANGUAGES,
    MODEL_SIZES,
    SETTINGS_APP,
    SETTINGS_ORG,
    DockedWindow,
    FocusPill,
    SettingsDialog,
)

if TYPE_CHECKING:
    from ecoa.config import UIConfig
    from ecoa.events import StatusEvent, TranscriptEvent

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import QEasingCurve, QObject, QPropertyAnimation, QSettings, QTimer, pyqtSignal
    from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap
    from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
else:  # pragma: no cover
    class QObject:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


VIEWS = ("focus", "docked")

#: AppState value -> (status-dot key, human label, default placeholder)
_STATE_UI: dict[str, tuple[str, str, str]] = {
    "loading": ("loading", "Carregando modelo…", "Carregando o modelo de voz…"),
    "ready": ("ready", "Pausado", "Aperte play (ou Ctrl+Alt+L) e comece a falar."),
    "listening": ("listening", "Ouvindo", "Ouvindo… pode falar."),
    "speaking": ("speaking", "Escutando você", "Ouvindo…"),
    "processing": ("processing", "Transcrevendo…", "Transcrevendo…"),
    "error": ("error", "Erro", "Algo deu errado."),
}


def _state_key(state: Any) -> str:
    """AppState (str Enum) or plain string -> lowercase key, without importing events."""
    return str(getattr(state, "value", state)).lower()


class PremiumUI(QObject):
    """Owns FocusPill, DockedWindow, SettingsDialog and the tray icon."""

    requestToggleListen = pyqtSignal()
    requestToggleMode = pyqtSignal()
    requestQuit = pyqtSignal()
    requestCopyLast = pyqtSignal()
    requestClear = pyqtSignal()
    requestSettings = pyqtSignal(object)      # dict, see module docstring
    viewChanged = pyqtSignal(str)

    def __init__(self, cfg: "UIConfig | None" = None, parent: "QObject | None" = None,
                 hotkeys: Any = None) -> None:
        require_qt()
        if QApplication.instance() is None:
            raise RuntimeError("Create a QApplication before PremiumUI")
        super().__init__(parent)
        self.cfg = cfg
        self.hotkeys = hotkeys
        self._settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._prefs = self._load_prefs()
        self._state = "loading"
        self._listening = False
        self._mode = str(getattr(cfg, "start_mode", "overlay") or "overlay").lower()
        view = str(self._settings.value("view", "focus") or "focus")
        self._view = view if view in VIEWS else "focus"
        self._visible = False
        self._dialog: SettingsDialog | None = None
        self._anims: list[QPropertyAnimation] = []
        self._icon_cache: dict[str, QIcon] = {}

        apply_theme(self._theme_from(self._prefs))

        self.pill = FocusPill(self._settings)
        self.dock = DockedWindow(self._settings)
        self._wire()
        self._build_menu()
        self._build_tray()

        self.set_mode(self._mode)
        self._apply_state("loading", None, "", "")
        QApplication.instance().aboutToQuit.connect(self._on_about_to_quit)

    # ================================================================== preferences
    def _load_prefs(self) -> dict[str, Any]:
        s = self._settings
        try:
            opacity = float(s.value("settings/opacity", getattr(self.cfg, "opacity", 0.92)))
        except (TypeError, ValueError):
            opacity = 0.92
        theme = str(s.value("settings/theme", "dark") or "dark")
        lang = s.value("settings/language", "auto")
        return {
            "model_size": str(s.value("settings/model_size", "small") or "small"),
            "language": None if lang in (None, "", "auto") else str(lang),
            "opacity": max(0.4, min(1.0, opacity)),
            "theme": theme if theme in THEMES else "dark",
            "accent": str(s.value("settings/accent", DEFAULT_ACCENT) or DEFAULT_ACCENT),
            "push_to_talk": str(s.value(
                "settings/push_to_talk", getattr(self.hotkeys, "push_to_talk", "<ctrl>+<alt>+<space>"))),
            "toggle_listen": str(s.value(
                "settings/toggle_listen", getattr(self.hotkeys, "toggle_listen", "<ctrl>+<alt>+l"))),
            "push_to_talk_qt": self._qt_shortcut(str(s.value(
                "settings/push_to_talk", getattr(self.hotkeys, "push_to_talk", "<ctrl>+<alt>+<space>"))),
                "Ctrl+Alt+Space"),
            "toggle_listen_qt": self._qt_shortcut(str(s.value(
                "settings/toggle_listen", getattr(self.hotkeys, "toggle_listen", "<ctrl>+<alt>+l"))),
                "Ctrl+Alt+L"),
            "toggle_visibility": str(s.value(
                "settings/toggle_visibility", getattr(self.hotkeys, "toggle_visibility", "<ctrl>+<alt>+h"))),
            "toggle_visibility_qt": self._qt_shortcut(str(s.value(
                "settings/toggle_visibility", getattr(self.hotkeys, "toggle_visibility", "<ctrl>+<alt>+h"))),
                "Ctrl+Alt+H"),
        }

    @staticmethod
    def _qt_shortcut(value: str, fallback: str) -> str:
        import re
        text = value.lower()
        for src, dst in (("<ctrl>", "Ctrl"), ("<alt>", "Alt"), ("<shift>", "Shift"),
                         ("<cmd>", "Meta"), ("<space>", "Space"), ("<enter>", "Enter"),
                         ("<esc>", "Esc"), ("<tab>", "Tab"), ("<backspace>", "Backspace"),
                         ("<delete>", "Delete"), ("<up>", "Up"), ("<down>", "Down"),
                         ("<left>", "Left"), ("<right>", "Right")):
            text = text.replace(src, dst)
        text = re.sub(r"<f(\d+)>", r"F\1", text)
        text = text.replace("<", "").replace(">", "")
        text = text.replace("+", "+")
        return text if "+" in text else fallback

    def _save_prefs(self) -> None:
        s = self._settings
        p = self._prefs
        s.setValue("settings/model_size", p["model_size"])
        s.setValue("settings/language", p["language"] or "auto")
        s.setValue("settings/opacity", float(p["opacity"]))
        s.setValue("settings/theme", p["theme"])
        s.setValue("settings/accent", p["accent"])
        s.setValue("settings/push_to_talk", p["push_to_talk"])
        s.setValue("settings/toggle_listen", p["toggle_listen"])
        s.setValue("settings/toggle_visibility", p["toggle_visibility"])
        s.sync()

    def _theme_from(self, prefs: dict[str, Any]) -> Theme:
        return Theme(
            name=str(prefs.get("theme") or "dark"),
            accent_hex=str(prefs.get("accent") or DEFAULT_ACCENT),
            opacity=float(prefs.get("opacity") or 0.92),
            font_family=str(getattr(self.cfg, "font_family", "") or "Segoe UI"),
        )

    @property
    def preferences(self) -> dict[str, Any]:
        """Persisted settings (same keys as ``requestSettings``)."""
        return dict(self._prefs)

    # ================================================================== construction
    def _wire(self) -> None:
        p, d = self.pill, self.dock
        p.requestToggleListen.connect(self.requestToggleListen.emit)
        p.requestDock.connect(lambda: self.set_view("docked"))
        p.requestContextMenu.connect(self._popup_menu)
        d.requestToggleListen.connect(self.requestToggleListen.emit)
        d.requestFocusView.connect(lambda: self.set_view("focus"))
        d.requestSettings.connect(self.open_settings)
        d.requestCopy.connect(self.requestCopyLast.emit)
        d.requestClear.connect(self._on_clear)
        d.requestHide.connect(self.hide)
        d.requestToggleMode.connect(self.requestToggleMode.emit)
        d.requestContextMenu.connect(self._popup_menu)

    def _build_menu(self) -> None:
        """One QMenu shared by the tray and both windows' right-click."""
        self.menu = QMenu()
        self._act_listen = self.menu.addAction("Start listening")
        self._act_listen.triggered.connect(lambda *_: self.requestToggleListen.emit())
        self._act_mode = self.menu.addAction("Switch to typing mode")
        self._act_mode.triggered.connect(lambda *_: self.requestToggleMode.emit())
        self.menu.addSeparator()
        group = QActionGroup(self.menu)
        group.setExclusive(True)
        self._act_focus = QAction("Focus pill", self.menu, checkable=True)
        self._act_docked = QAction("Full view (docked)", self.menu, checkable=True)
        for act, view in ((self._act_focus, "focus"), (self._act_docked, "docked")):
            group.addAction(act)
            self.menu.addAction(act)
            act.triggered.connect(lambda _c=False, v=view: self.set_view(v))
        corner_menu = self.menu.addMenu("Full view corner")
        for corner, label in (("top-left", "Top left"), ("top-right", "Top right"),
                              ("bottom-left", "Bottom left"), ("bottom-right", "Bottom right")):
            action = corner_menu.addAction(label)
            action.triggered.connect(lambda _checked=False, c=corner: self.dock.set_corner(c))
        self._act_visible = self.menu.addAction("Hide")
        self._act_visible.triggered.connect(lambda *_: self.setVisible(not self._visible))
        self.menu.addSeparator()
        self._act_copy = self.menu.addAction("Copy last")
        self._act_copy.triggered.connect(lambda *_: self.requestCopyLast.emit())
        self._act_clear = self.menu.addAction("Clear history")
        self._act_clear.triggered.connect(lambda *_: self._on_clear())
        self._act_settings = self.menu.addAction("Settings…")
        self._act_settings.triggered.connect(lambda *_: self.open_settings())
        self.menu.addSeparator()
        act_quit = self.menu.addAction("Quit Ecoa")
        act_quit.triggered.connect(lambda *_: self.requestQuit.emit())
        self.menu.aboutToShow.connect(self._refresh_menu)

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.info("ui: no system tray available; tray icon disabled")
            return
        self.tray = QSystemTrayIcon(self._tray_icon("idle"), self)
        self.tray.setContextMenu(self.menu)
        self.tray.setToolTip("Ecoa")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _tray_icon(self, role: str) -> "QIcon":
        """Mic glyph in the state colour on a dark disc (readable on light and dark taskbars)."""
        color = to_hex(current_theme().rgba(role))
        icon = self._icon_cache.get(color)
        if icon is not None:
            return icon
        pm = QPixmap(64, 64)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(255, 255, 255, 40))
        p.setBrush(QColor(17, 20, 28, 235))
        p.drawEllipse(2, 2, 60, 60)
        p.drawPixmap(14, 14, svg_icon_image("mic", color, 36))
        p.end()
        icon = self._icon_cache[color] = QIcon(pm)
        return icon

    # ================================================================== OverlayGUI API
    @guarded
    def on_transcript(self, ev: "TranscriptEvent") -> None:
        """Partial -> provisional (muted italic); final -> committed + settle animation."""
        text = (getattr(ev, "text", "") or "").strip()
        uid = int(getattr(ev, "utterance_id", 0) or 0)
        if not getattr(ev, "is_final", False):
            self.pill.sentence.set_partial(uid, text)
            self.dock.history.set_partial(uid, text)
            return
        self.pill.sentence.commit_final(uid, text)
        self.dock.history.commit_final(uid, text)
        ms = float(getattr(ev, "time_to_text_ms", 0.0) or 0.0) or float(getattr(ev, "latency_ms", 0.0) or 0.0)
        if text and ms > 0:
            self.dock.set_latency(ms)
            tip = [f"End-to-end: {ms:.0f} ms"]
            for attr, fmt in (("latency_ms", "Inference: {:.0f} ms"), ("rtf", "RTF: {:.2f}"),
                              ("audio_s", "Audio: {:.1f} s")):
                val = getattr(ev, attr, 0) or 0
                if val:
                    tip.append(fmt.format(val))
            self.dock.latency.setToolTip("\n".join(tip))
        lang = getattr(ev, "language", None)
        if lang:
            self.dock.set_language(lang)

    @guarded
    def on_level(self, rms: float) -> None:
        """Mic RMS (linear, 0..1) -> waveform. Ignored unless listening."""
        if not self._listening:
            return
        target = self.dock if self._view == "docked" else self.pill
        target.wave.push_level(float(rms))

    @guarded
    def on_state(self, st: "StatusEvent") -> None:
        key = _state_key(getattr(st, "state", "ready"))
        self._apply_state(key, getattr(st, "progress", None), getattr(st, "message", "") or "",
                          getattr(st, "detail", "") or "")

    @guarded
    def set_mode(self, mode: str) -> None:
        self._mode = "typing" if str(mode).lower() == "typing" else "overlay"
        self.dock.set_mode(self._mode)

    @guarded
    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        if self._visible:
            (self.dock if self._view == "docked" else self.pill).toast(str(msg), str(level or "info"), int(ms))
        elif self.tray is not None and str(level).lower() in ("warn", "warning", "error"):
            icon = (QSystemTrayIcon.MessageIcon.Critical if str(level).lower() == "error"
                    else QSystemTrayIcon.MessageIcon.Warning)
            self.tray.showMessage("Ecoa", str(msg), icon, int(ms))

    @guarded
    def show(self) -> None:
        self.setVisible(True)

    @guarded
    def hide(self) -> None:
        self.setVisible(False)

    def isVisible(self) -> bool:  # noqa: N802 - mirrors QWidget API
        return self._visible

    @guarded
    def setVisible(self, visible: bool) -> None:  # noqa: N802 - mirrors QWidget API
        visible = bool(visible)
        self._visible = visible
        win = self._window(self._view)
        if visible:
            self._fade_in(win)
        else:
            self.pill.save_position()
            self._fade_out(self.pill)
            self._fade_out(self.dock)

    # ================================================================== extra API
    @guarded
    def set_view(self, view: str) -> None:
        """Switch between the Focus pill and the docked Full view (cross-fade)."""
        view = view if view in VIEWS else "focus"
        if view == self._view:
            if self._visible:
                self._fade_in(self._window(view))
            return
        old = self._window(self._view)
        self._view = view
        self._settings.setValue("view", view)
        if self._visible:
            self._fade_out(old)
            self._fade_in(self._window(view))
        self.viewChanged.emit(view)

    @guarded
    def toggle_view(self) -> None:
        self.set_view("docked" if self._view == "focus" else "focus")

    @property
    def view(self) -> str:
        return self._view

    @property
    def last_text(self) -> str:
        return self.dock.history.last_final

    @guarded
    def clear(self) -> None:
        """Clear the transcript locally (does not emit requestClear)."""
        self.pill.sentence.clear_all()
        self.dock.history.clear_all()

    @guarded
    def open_settings(self) -> None:
        if self._dialog is not None:
            self._dialog.raise_()
            self._dialog.activateWindow()
            return
        parent = self.dock if (self._visible and self._view == "docked") else None
        dlg = SettingsDialog(self._prefs, parent)
        dlg.previewChanged.connect(self._on_preview)
        dlg.saved.connect(self._on_settings_saved)
        dlg.finished.connect(self._on_dialog_finished)
        self._dialog = dlg
        dlg.center_on(parent)
        dlg.open()                 # modal, but does not spin a nested event loop

    # ================================================================== internals
    def _window(self, view: str) -> Any:
        return self.dock if view == "docked" else self.pill

    def _fade_in(self, win: Any) -> None:
        if not win.isVisible():
            win.setWindowOpacity(0.0)
            win.show()               # WA_ShowWithoutActivating: never steals focus
            if win is self.dock:
                win.reanchor()
        win.raise_()
        self._animate_opacity(win, win.windowOpacity(), 1.0, MOTION["base"], hide_at_end=False)

    def _fade_out(self, win: Any) -> None:
        if win.isVisible():
            self._animate_opacity(win, win.windowOpacity(), 0.0, MOTION["fast"], hide_at_end=True)

    def _animate_opacity(self, win: Any, start: float, end: float, ms: int, hide_at_end: bool) -> None:
        for a in list(self._anims):
            if a.targetObject() is win:
                a.stop()
                self._anims.remove(a)
        anim = QPropertyAnimation(win, b"windowOpacity", self)
        anim.setDuration(int(ms))
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def done() -> None:
            try:
                if hide_at_end:
                    win.hide()
                    win.setWindowOpacity(1.0)
                if anim in self._anims:
                    self._anims.remove(anim)
            except RuntimeError:
                pass

        anim.finished.connect(done)
        self._anims.append(anim)
        anim.start()

    def _apply_state(self, key: str, progress: float | None, message: str, detail: str) -> None:
        prev = self._state
        self._state = key
        dot_key, label, placeholder = _STATE_UI.get(key, (key, key.title(), ""))
        if key in ("listening", "speaking"):
            self._listening = True
        elif key == "processing":
            self._listening = prev in ("listening", "speaking", "processing") and self._listening
        else:
            self._listening = False
        if key == "loading" and progress is not None:
            label = f"Loading model… {int(max(0.0, min(1.0, float(progress))) * 100)}%"

        wave_mode = "error" if key == "error" else ("active" if self._listening else "paused")
        for win in (self.pill, self.dock):
            win.dot.set_state(dot_key)
            win.wave.set_mode(wave_mode)
            win.set_listening(self._listening)
        self.pill.btn_listen.setEnabled(key != "loading")
        self.dock.btn_listen.setEnabled(key != "loading")
        self.dock.state_label.setText(label)
        self.dock.state_label.setToolTip(" · ".join(x for x in (message, detail) if x) or label)
        self.pill.setToolTip(label if not detail else f"{label} · {detail}")
        ph = message if (message and key in ("loading", "error")) else placeholder
        self.pill.sentence.set_placeholder(ph)
        self.dock.history.set_placeholder(ph)

        if self.tray is not None:
            role = {"listening": "success", "speaking": "success", "processing": "warning",
                    "loading": "warning", "error": "danger"}.get(key, "idle")
            self.tray.setIcon(self._tray_icon(role))
            self.tray.setToolTip(f"Ecoa — {label}" + (f"\n{message}" if message else ""))
        if key == "error" and message and prev != "error":
            self.toast(message, "error", 4000)

    def _refresh_menu(self) -> None:
        self._act_listen.setText("Pause listening" if self._listening else "Start listening")
        self._act_listen.setEnabled(self._state != "loading")
        self._act_mode.setText("Switch to overlay mode" if self._mode == "typing" else "Switch to typing mode")
        self._act_focus.setChecked(self._view == "focus")
        self._act_docked.setChecked(self._view == "docked")
        self._act_visible.setText("Hide" if self._visible else "Show")
        self._act_copy.setEnabled(bool(self.last_text))

    @guarded
    def _popup_menu(self, global_pos: Any) -> None:
        self.menu.popup(global_pos)

    @guarded
    def _on_clear(self) -> None:
        self.clear()
        self.requestClear.emit()

    @guarded
    def _on_tray_activated(self, reason: Any) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.setVisible(not self._visible)
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.set_view("docked")
            self.show()

    @guarded
    def _on_preview(self, values: Any) -> None:
        """Live preview from the dialog (opacity / theme / accent) - not persisted."""
        merged = dict(self._prefs)
        merged.update({k: v for k, v in dict(values).items() if v is not None})
        apply_theme(self._theme_from(merged))

    @guarded
    def _on_settings_saved(self, values: Any) -> None:
        vals = dict(values)
        self._prefs.update(vals)
        self._save_prefs()
        apply_theme(self._theme_from(self._prefs))
        self.requestSettings.emit({k: self._prefs.get(k) for k in
                                   ("model_size", "language", "opacity", "theme", "accent",
                                    "push_to_talk", "toggle_listen", "toggle_visibility")})
        self.toast("Settings saved", "success", 1800)

    @guarded
    def _on_dialog_finished(self, _result: int) -> None:
        if self._dialog is not None:
            self._dialog.deleteLater()
        self._dialog = None

    @guarded
    def _on_about_to_quit(self) -> None:
        self.pill.save_position()
        self._settings.sync()
        if self.tray is not None:
            self.tray.hide()     # avoids a "ghost" tray icon on Windows


# =========================================================================== demo
def _demo(argv: list[str] | None = None) -> int:  # pragma: no cover - interactive
    parser = argparse.ArgumentParser(description="PremiumUI demo with fake events")
    parser.add_argument("--quit-after", type=float, default=0.0, help="auto-quit after N seconds")
    parser.add_argument("--view", choices=VIEWS, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not QT_AVAILABLE:
        print("PyQt6 is not installed: the premium UI demo cannot run.")
        return 1

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Ecoa")
    app.setQuitOnLastWindowClosed(False)
    ui = PremiumUI(SimpleNamespace(opacity=0.92, font_family="Segoe UI", start_mode="overlay"))
    ui.requestQuit.connect(app.quit)
    ui.requestCopyLast.connect(lambda: (QApplication.clipboard().setText(ui.last_text),
                                        ui.toast("Copied last transcript", "info")))
    ui.requestSettings.connect(lambda d: log.info("demo: requestSettings %s", d))
    mode = {"value": "overlay"}

    def toggle_mode() -> None:
        mode["value"] = "typing" if mode["value"] == "overlay" else "overlay"
        ui.set_mode(mode["value"])

    ui.requestToggleMode.connect(toggle_mode)
    if args.view:
        ui.set_view(args.view)
    ui.show()

    def status(state: str, message: str = "", progress: float | None = None) -> None:
        ui.on_state(SimpleNamespace(state=state, message=message, detail="small · int8 · cpu",
                                    progress=progress))

    def transcript(uid: int, text: str, final: bool, ms: float = 0.0) -> None:
        ui.on_transcript(SimpleNamespace(utterance_id=uid, text=text, is_final=final,
                                         time_to_text_ms=ms, latency_ms=ms * 0.7, rtf=0.31,
                                         audio_s=2.4, language="pt"))

    sim = {"speaking": False, "listening": False, "t": 0.0}

    def level_tick() -> None:
        # Fake mic RMS: syllable-rate modulation while speaking, room noise otherwise.
        sim["t"] += 0.05
        if sim["speaking"]:
            syl = 0.5 + 0.5 * math.sin(sim["t"] * 2 * math.pi * 4.3)
            rms = 0.02 + 0.16 * syl * random.uniform(0.6, 1.0)
        else:
            rms = random.uniform(0.001, 0.004)
        ui.on_level(rms)

    level_timer = QTimer()
    level_timer.timeout.connect(level_tick)
    level_timer.start(50)          # ~20 Hz, like AudioStreamer's throttled callback

    sentences = [
        "Olá, este é o Ecoa com a nova interface premium.",
        "O texto provisório aparece em itálico e depois se confirma com um destaque suave.",
        "Agora estamos no modo completo, ancorado na borda da tela.",
        "Quando você para de falar, a onda decai e o status volta para verde.",
        "Pronto — a transcrição continua fluindo sem roubar o foco da janela ativa.",
    ]
    steps: list[tuple[int, Callable[[], None]]] = []

    def at(delay_ms: int, fn: Callable[[], None]) -> None:
        steps.append((delay_ms, fn))

    for i in range(0, 101, 10):
        at(120, lambda p=i: status("loading", "Downloading small model…", p / 100.0))
    at(300, lambda: status("ready", "Model ready"))
    at(900, lambda: (sim.update(listening=True), status("listening")))
    for uid, sentence in enumerate(sentences, start=1):
        words = sentence.split()
        at(700, lambda: (sim.update(speaking=True), status("speaking")))
        for n in range(2, len(words) + 1, 2):
            at(380, lambda u=uid, w=words, k=n: transcript(u, " ".join(w[:k]), False))
        at(300, lambda: (sim.update(speaking=False), status("processing")))
        at(450, lambda u=uid, s=sentence: (transcript(u, s, True, random.uniform(280, 900)),
                                           status("listening")))
        if uid == 2:
            at(900, lambda: ui.set_view("docked"))
        if uid == 3:
            at(600, lambda: ui.toast("Tip: Ctrl+, opens Settings in the docked view", "info", 3000))
        if uid == 4:
            at(600, lambda: ui.toast("Mic level is low — move closer", "warn", 2500))
    at(1500, lambda: (sim.update(listening=False), status("ready")))
    at(1200, lambda: ui.set_view("focus"))

    def run(idx: int = 0) -> None:
        if idx >= len(steps):
            return
        delay, fn = steps[idx]

        def fire() -> None:
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("demo step failed")
            run(idx + 1)

        QTimer.singleShot(delay, fire)

    run()
    if args.quit_after > 0:
        QTimer.singleShot(int(args.quit_after * 1000), app.quit)
    return app.exec()


if __name__ == "__main__":
    sys.exit(_demo())
