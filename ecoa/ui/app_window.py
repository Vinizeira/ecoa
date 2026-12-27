"""
PremiumUI - façade over the premium windows, drop-in compatible with ``OverlayGUI``.

``main.py`` can swap ``OverlayGUI(cfg.ui)`` for ``PremiumUI(cfg.ui)`` unchanged:

=====================  ==========================================================
OverlayGUI contract    PremiumUI
=====================  ==========================================================
signals                requestToggleListen, requestToggleMode, requestQuit,
                       requestCopyLast, requestClear  (+ requestSettings(dict),
                       requestGpuReload, viewChanged(str), visibilityChanged(bool))
on_transcript(ev)      partial -> live card; final -> committed card (timestamp,
                       language chip, copy button) with a settle animation
on_level(rms)          waveform (dBFS mapping, fast attack / slow release)
on_state(st)           status dot + waveform mode + listen button + mascot + tray icon
set_mode(mode)         OVERLAY / TYPING chip
toast(msg, level, ms)  in-window toast (tray balloon for warn/error while hidden)
show / hide / isVisible / setVisible
=====================  ==========================================================

Tray-first: the tray icon is always there; clicking it toggles the window, double-click opens
the Full (docked) view. The Focus view is an "island": the pill only shows while loading,
listening, transcribing or on error, then lingers ~2 s with the result (or a toast) and hides.
It sits top-centre; drag its side edges to resize (QSettings); the tray menu restores the default.
Closing/hiding the window never quits Ecoa; "Sair do Ecoa" in the tray menu does. The first
time the window is hidden a balloon explains where Ecoa went and how to reopen it.

Updates: ``start_update_check_soon()`` (called by main at startup) and ``check_for_updates()``
(tray menu / Settings) drive :class:`ecoa.ui.updates.UpdateController`; a newer release shows
the "Nova versão disponível" card in the docked window, a pill toast and a tray balloon. After
the user confirms "Instalar e reiniciar" the installer starts and ``requestQuitForUpdate`` asks
main to release the single-instance mutex and quit.

Extra API: ``set_view("focus" | "docked")``, ``toggle_view()``, ``open_settings()``,
``clear()``, ``last_text``. ``requestSettings`` emits every preference when the user saves:
``model_size, language, opacity, theme, accent, idle_unload_min, native_backdrop``, the
four hotkeys (``push_to_talk, toggle_listen, toggle_mode, toggle_visibility``, pynput
syntax) and ``use_gpu, mic_device, auto_stop_silence_s, remove_fillers, vocabulary,
window_title_hint, ai_cleanup`` (see :data:`PREF_KEYS`). The Anthropic API key is never part of
it: the dialog stores it in the credential store itself. Hotkeys live in config.json (``HotkeyConfig``) - the UI only mirrors them.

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

from ecoa.infrastructure.hotkeys import format_combo

from .theme import ASSETS_DIR, DEFAULT_ACCENT, MOTION, THEMES, Theme, apply_theme, current_theme, to_hex
from .ui_components import QT_AVAILABLE, guarded, install_button_motion, require_qt, rms_to_level
from .windows import (
    ANCHOR_LABELS,
    ANCHORS,
    SETTINGS_APP,
    SETTINGS_ORG,
    DockedWindow,
    FocusPill,
    SettingsDialog,
)
from .settings_dialog import GpuInstaller, ISLAND_POSITIONS
from . import gpu_hint
from .mascot import REACTION_MS, SUCCESS_FOR_MS
from .updates import KEY_AUTO, UpdateController
from ecoa.infrastructure.speech_out import SpeechOut

if TYPE_CHECKING:
    from ecoa.application.settings import HotkeyConfig, ModelConfig, UIConfig
    from ecoa.application.contracts import StatusEvent, TranscriptEvent

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import (
        QEasingCurve,
        QObject,
        QPoint,
        QPropertyAnimation,
        QRect,
        QSettings,
        QTimer,
        Qt,
        pyqtSignal,
    )
    from PyQt6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter, QPixmap
    from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox, QMenu, QSystemTrayIcon
else:  # pragma: no cover
    class QObject:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


VIEWS = ("focus", "docked")

#: AppState value -> (status-dot key, human label)
_STATE_UI: dict[str, tuple[str, str]] = {
    "loading": ("loading", "Carregando modelo…"),
    "ready": ("ready", "Pronto para falar"),
    "listening": ("listening", "Ouvindo"),
    "speaking": ("speaking", "Ouvindo"),
    "processing": ("processing", "Transcrevendo…"),
    "error": ("error", "Erro"),
}

#: short labels for the pill (one word, never a sentence)
_PILL_LABEL = {"loading": "Carregando", "ready": "Pronto", "listening": "Ouvindo", "speaking": "Ouvindo",
               "processing": "Transcrevendo", "error": "Erro"}

#: docked status chip beside the header mascot holds ~46 px of text: shorter words for the long labels
_TINY_LABEL = {"Carregando": "Abrindo", "Transcrevendo": "Gerando", "Em espera": "Espera"}

#: states that keep the island (Focus pill) on screen; it hides ISLAND_LINGER_MS after leaving them
_ISLAND_ACTIVE = ("loading", "listening", "speaking", "processing", "error")
_ISLAND_DICTATING = ("listening", "speaking", "processing")
ISLAND_LINGER_MS = 1800
DICTATION_MILESTONE = 100              # every Nth finished dictation the mascot celebrates

#: preferences emitted by requestSettings (see module docstring)
PREF_KEYS = ("model_size", "language", "opacity", "theme", "accent", "idle_unload_min",
             "native_backdrop", "push_to_talk", "toggle_listen", "toggle_mode", "toggle_visibility", "read_aloud",
             "use_gpu", "mic_device", "auto_stop_silence_s", "remove_fillers", "vocabulary",
             "window_title_hint", "ai_cleanup", "correction_suggestions", "writing_profile",
             "personal_templates", "active_template", "meeting_mode")


def _state_key(state: Any) -> str:
    """AppState (str Enum) or plain string -> lowercase key, without importing events."""
    return str(getattr(state, "value", state)).lower()


class PremiumUI(QObject):
    """Owns FocusPill, DockedWindow, SettingsDialog and the tray icon."""

    requestToggleListen = pyqtSignal()
    requestToggleMode = pyqtSignal()
    requestQuit = pyqtSignal()
    requestCopyLast = pyqtSignal()
    requestKeepEntry = pyqtSignal(float)      # created_at of a copied history card
    requestCorrectionUndo = pyqtSignal(object)
    requestClear = pyqtSignal()
    requestMeetingSummary = pyqtSignal(str)
    requestSettings = pyqtSignal(object)      # dict, see module docstring
    requestHotkeysPaused = pyqtSignal(bool)   # Settings is recording a shortcut: mute the global ones
    requestGpuReload = pyqtSignal()           # NVIDIA libs finished downloading: reload the model
    requestQuitForUpdate = pyqtSignal()       # installer started: release the mutex and quit
    viewChanged = pyqtSignal(str)
    visibilityChanged = pyqtSignal(bool)

    def __init__(self, cfg: "UIConfig | None" = None, parent: "QObject | None" = None,
                 hotkeys: "HotkeyConfig | None" = None, model: "ModelConfig | None" = None,
                 app_cfg: Any = None) -> None:
        require_qt()
        if QApplication.instance() is None:
            raise RuntimeError("Create a QApplication before PremiumUI")
        super().__init__(parent)
        self.cfg = cfg
        self._speech = SpeechOut()
        self.hotkeys = hotkeys
        self.model_cfg = model
        self.app_cfg = app_cfg
        self._settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._prefs = self._load_prefs()
        self._state = "loading"
        self._model_ready = True
        self._progress: float | None = None
        self._error_message = ""
        self._listening = False
        self._mode = str(getattr(cfg, "start_mode", "typing") or "typing").lower()
        view = str(self._settings.value("view", "focus") or "focus")
        self._view = view if view in VIEWS else "focus"
        if self._prefs["meeting_mode"]:
            previous = str(self._settings.value("meeting/previous_view", self._view) or self._view)
            if previous not in VIEWS:
                previous = self._view
            self._settings.setValue("meeting/previous_view", previous)
            self._view = "docked"
            self._settings.setValue("view", self._view)
        self._visible = False
        self._dialog: SettingsDialog | None = None
        self._anims: list[QPropertyAnimation] = []
        self._icon_cache: dict[str, QIcon] = {}
        self._tray_click = QTimer(self)
        self._tray_click.setSingleShot(True)
        self._tray_click.timeout.connect(self._tray_single_click)
        self._island_linger = QTimer(self)
        self._island_linger.setSingleShot(True)
        self._island_linger.timeout.connect(self._sync_island)
        self.gpu_installer = GpuInstaller(self)
        self.gpu_installer.finished.connect(self._on_gpu_finished)
        from .settings_sections import ModelDownloadManager
        self.model_downloads = ModelDownloadManager(self)
        self.model_downloads.finished.connect(self._on_model_download_finished)

        apply_theme(self._theme_from(self._prefs))
        install_button_motion()      # before any window is built, so every QPushButton gets it

        self.pill = FocusPill(self._settings)
        self.dock = DockedWindow(self._settings)
        self.dock.history.retain_until_clear = bool(self._prefs["meeting_mode"])
        self.dock.set_native_backdrop(bool(self._prefs["native_backdrop"]))
        self.updates = UpdateController(self._settings, self)
        self._update_balloon = False
        self._wire()
        self._build_menu()
        self._refresh_menu()
        self._build_tray()

        self.set_mode(self._mode)
        self._sync_hotkey_hints()
        self._apply_state("loading", None, "", "", True)
        QApplication.instance().aboutToQuit.connect(self._on_about_to_quit)

    # ================================================================== preferences
    def _load_prefs(self) -> dict[str, Any]:
        """UI prefs from QSettings; engine prefs and hotkeys from config.json (single source)."""
        s = self._settings
        try:
            opacity = float(s.value("settings/opacity", getattr(self.cfg, "opacity", 0.92)))
        except (TypeError, ValueError):
            opacity = 0.92
        theme = str(s.value("settings/theme", "dark") or "dark")
        hk, mc = self.hotkeys, self.model_cfg
        lang = getattr(mc, "language", None) if mc is not None else s.value("settings/language", "auto")
        backdrop = s.value("ui/native_backdrop", getattr(self.cfg, "native_backdrop", False), type=bool)
        island_position = str(s.value("island/position", "top") or "top")
        if island_position not in ("top", "bottom", "left", "right"):
            island_position = "top"
        return {
            "model_size": str(getattr(mc, "model_size", None) or s.value("settings/model_size", "small") or "small"),
            "language": None if lang in (None, "", "auto") else str(lang),
            "opacity": max(0.4, min(1.0, opacity)),
            "theme": "light" if theme == "light" else "dark",    # v3: "custom" folded into dark + accent
            # v3: the old signature cyan was the default, not a choice; move it to the new default.
            "accent": DEFAULT_ACCENT if str(s.value("settings/accent", "") or "").upper() in ("", "#22D3EE")
            else str(s.value("settings/accent")),
            "island_position": island_position,
            "idle_unload_min": int(getattr(mc, "idle_unload_min", 10) if mc is not None else 10),
            "native_backdrop": bool(backdrop),
            "push_to_talk": getattr(hk, "push_to_talk", "<ctrl>+<alt>+<space>"),
            "toggle_listen": getattr(hk, "toggle_listen", "<ctrl>+<alt>+l"),
            "toggle_mode": getattr(hk, "toggle_mode", "<ctrl>+<alt>+m"),
            "toggle_visibility": getattr(hk, "toggle_visibility", "<ctrl>+<alt>+e"),
            "read_aloud": getattr(hk, "read_aloud", "<ctrl>+<alt>+r"),
            "use_gpu": str(getattr(mc, "device", "auto") or "auto") != "cpu",
            "auto_update_check": bool(s.value(KEY_AUTO, True, type=bool)),
            **self._engine_prefs(),
        }

    def _engine_prefs(self) -> dict[str, Any]:
        """Microphone / words / cleanup prefs from config.json (via the AppConfig)."""
        app = self.app_cfg
        audio, text = getattr(app, "audio", None), getattr(app, "text", None)
        return {
            "mic_device": getattr(audio, "device", None),
            "auto_stop_silence_s": int(getattr(audio, "auto_stop_silence_s", 0) or 0),
            "remove_fillers": bool(getattr(text, "remove_fillers", True)),
            "vocabulary": list(getattr(text, "vocabulary", []) or []),
            "window_title_hint": bool(getattr(text, "window_title_hint", False)),
            "ai_cleanup": bool(getattr(text, "ai_cleanup", False)),
            "correction_suggestions": bool(getattr(text, "correction_suggestions", False)),
            "writing_profile": getattr(text, "writing_profile", "standard"),
            "personal_templates": list(getattr(text, "personal_templates", []) or []),
            "active_template": getattr(text, "active_template", ""),
            "meeting_mode": bool(getattr(app.ui, "meeting_mode", False)) if getattr(app, "ui", None) is not None else False,
        }

    def _save_prefs(self) -> None:
        """UI-only prefs go to QSettings; the rest is persisted by main (config.json)."""
        s = self._settings
        p = self._prefs
        s.setValue("settings/opacity", float(p["opacity"]))
        s.setValue("settings/theme", p["theme"])
        s.setValue("settings/accent", p["accent"])
        s.setValue("island/position", p["island_position"])
        s.setValue("ui/native_backdrop", bool(p["native_backdrop"]))
        s.setValue(KEY_AUTO, bool(p.get("auto_update_check", True)))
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

    def _sync_hotkey_hints(self) -> None:
        self.dock.set_shortcut_hint(self._prefs["toggle_listen"])
        self.pill.hint.set_shortcut(self._prefs["toggle_listen"])

    # ================================================================== construction
    def _wire(self) -> None:
        p, d = self.pill, self.dock
        p.requestToggleListen.connect(self.requestToggleListen.emit)
        p.requestDock.connect(lambda: self.set_view("docked"))
        p.requestHide.connect(self.hide)
        p.requestContextMenu.connect(self._popup_menu)
        d.requestToggleListen.connect(self.requestToggleListen.emit)
        d.requestFocusView.connect(lambda: self.set_view("focus"))
        d.requestSettings.connect(self.open_settings)
        d.requestPickMic.connect(lambda: self.open_settings("microphone"))
        d.requestCopy.connect(self.requestCopyLast.emit)
        d.requestReadAloud.connect(self.read_aloud)
        d.requestClear.connect(self._on_clear)
        d.requestHide.connect(self.hide)
        d.requestToggleMode.connect(self.requestToggleMode.emit)
        d.requestContextMenu.connect(self._popup_menu)
        d.requestPositionMenu.connect(self._popup_position_menu)
        d.history.copied.connect(lambda _t: self._mascot_react("love"))     # the card swaps to "Copiado" inline
        d.history.keepRequested.connect(self.requestKeepEntry.emit)
        d.history.correctionUndoRequested.connect(self.requestCorrectionUndo.emit)
        n, u = d.update_notice, self.updates
        n.installRequested.connect(self._on_update_install)
        n.notesRequested.connect(self._open_release_notes)
        n.skipRequested.connect(self._on_update_skip)
        n.restartRequested.connect(self._on_update_restart)
        u.available.connect(self._on_update_available)
        u.upToDate.connect(self._on_up_to_date)
        u.checkFailed.connect(self._on_update_check_failed)
        u.progress.connect(n.show_progress)
        u.downloaded.connect(lambda _p: n.show_ready())
        u.failed.connect(self._on_update_failed)
        g = d.gpu_hint
        g.enableRequested.connect(lambda: self.open_settings("advanced"))
        g.neverRequested.connect(lambda: gpu_hint.mark_never(self._settings))

    def _build_menu(self) -> None:
        """One QMenu shared by the tray and both windows' right-click."""
        self.menu = QMenu()
        self._act_visible = self.menu.addAction("Mostrar o Ecoa")
        self._act_visible.triggered.connect(lambda *_: self.setVisible(not self._visible))
        font = self._act_visible.font()
        font.setBold(True)
        self._act_visible.setFont(font)
        self.menu.addSeparator()
        self._act_listen = self.menu.addAction("Começar a ouvir")
        self._act_listen.triggered.connect(lambda *_: self.requestToggleListen.emit())
        self._act_mode = self.menu.addAction("Alternar para digitação")
        self._act_mode.triggered.connect(lambda *_: self.requestToggleMode.emit())
        self._act_meeting = self.menu.addAction("Modo reunião")
        self._act_meeting.setCheckable(True)
        self._act_meeting.setChecked(bool(self._prefs.get("meeting_mode", False)))
        self._act_meeting.triggered.connect(self._toggle_meeting_mode)
        self.menu.addSeparator()
        group = QActionGroup(self.menu)
        group.setExclusive(True)
        self._act_focus = QAction("Pílula (compacta)", self.menu, checkable=True)
        self._act_docked = QAction("Visão completa", self.menu, checkable=True)
        for act, view in ((self._act_focus, "focus"), (self._act_docked, "docked")):
            group.addAction(act)
            self.menu.addAction(act)
            act.triggered.connect(lambda _c=False, v=view: self.set_view(v))
        self.menu.addAction("Restaurar tamanho padrão da pílula").triggered.connect(self.reset_island)

        def add_anchor_actions(menu: QMenu) -> dict[str, QAction]:
            group = QActionGroup(menu)
            group.setExclusive(True)
            actions: dict[str, QAction] = {}
            for anchor in ("float", "right", "left", "top-left", "top-right", "bottom-left", "bottom-right"):
                if anchor == "top-left":
                    menu.addSeparator()
                act = QAction(ANCHOR_LABELS[anchor], menu, checkable=True)
                group.addAction(act)
                menu.addAction(act)
                act.triggered.connect(lambda _c=False, a=anchor: self.dock.set_anchor(a))
                actions[anchor] = act
            return actions

        def add_pill_position_actions(menu: QMenu) -> dict[str, QAction]:
            group = QActionGroup(menu)
            group.setExclusive(True)
            actions: dict[str, QAction] = {}
            for position, label in ISLAND_POSITIONS:
                act = QAction(label, menu, checkable=True)
                group.addAction(act)
                menu.addAction(act)
                act.triggered.connect(lambda _c=False, p=position: self._set_pill_position(p))
                actions[position] = act
            return actions

        self.position_menu = self.menu.addMenu("Posição da visão completa")
        self._anchor_actions = add_anchor_actions(self.position_menu)
        self.pill_position_menu = self.menu.addMenu("Posição da pílula")
        self._pill_position_actions = add_pill_position_actions(self.pill_position_menu)

        # PremiumUI is a QObject facade, not a QWidget; menus must be parented
        # to a widget (or left unparented) for PyQt's overload resolution.
        self._quick_positions_menu = QMenu()
        self._quick_positions_menu.addActions(self.dock.overflow_actions)   # header icons that did not fit
        self._overflow_sep = self._quick_positions_menu.addSeparator()
        anchor_heading = self._quick_positions_menu.addAction("Posição da visão completa")
        anchor_heading.setEnabled(False)
        self._quick_anchor_actions = add_anchor_actions(self._quick_positions_menu)
        self._quick_positions_menu.addSeparator()
        pill_heading = self._quick_positions_menu.addAction("Posição da pílula")
        pill_heading.setEnabled(False)
        self._quick_pill_position_actions = add_pill_position_actions(self._quick_positions_menu)

        self.menu.addSeparator()
        self._act_copy = self.menu.addAction("Copiar o último trecho")
        self._act_copy.triggered.connect(lambda *_: self.requestCopyLast.emit())
        self._act_clear = self.menu.addAction("Limpar o histórico")
        self._act_clear.triggered.connect(lambda *_: self._on_clear())
        self.menu.addSeparator()
        self._act_summary = self.menu.addAction("Gerar resumo da reunião…")
        self._act_summary.triggered.connect(lambda *_: self._confirm_meeting_summary())
        self._act_export_txt = self.menu.addAction("Exportar reunião como texto…")
        self._act_export_txt.triggered.connect(lambda *_: self._export_meeting("txt"))
        self._act_export_md = self.menu.addAction("Exportar reunião como Markdown…")
        self._act_export_md.triggered.connect(lambda *_: self._export_meeting("md"))
        self._act_export_srt = self.menu.addAction("Exportar reunião como legenda (.srt)…")
        self._act_export_srt.triggered.connect(lambda *_: self._export_meeting("srt"))
        self._act_update = self.menu.addAction("Verificar atualizações")
        self._act_update.triggered.connect(lambda *_: self._on_update_action())
        self._act_settings = self.menu.addAction("Configurações…")
        self._act_settings.triggered.connect(lambda *_: self.open_settings())
        self.menu.addSeparator()
        act_quit = self.menu.addAction("Sair do Ecoa")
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
        self.tray.messageClicked.connect(self._on_tray_message_clicked)
        self.tray.show()

    def _tray_icon(self, role: str) -> "QIcon":
        """The Ecoa icon, with a small status badge in the state colour (none while idle)."""
        key = role
        icon = self._icon_cache.get(key)
        if icon is not None:
            return icon
        base = QPixmap(str(ASSETS_DIR / "ecoa-icon.png"))
        if base.isNull():                             # asset missing: draw a plain disc
            base = QPixmap(64, 64)
            base.fill(QColor(0, 0, 0, 0))
            p0 = QPainter(base)
            p0.setRenderHint(QPainter.RenderHint.Antialiasing)
            p0.setBrush(QColor(17, 20, 28, 235))
            p0.drawEllipse(2, 2, 60, 60)
            p0.end()
        pm = base.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if role != "idle":
            color = QColor(*current_theme().rgba(role)[:3])
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(QColor(11, 14, 20))
            p.setPen(QColor(255, 255, 255, 60))
            p.drawEllipse(36, 36, 26, 26)
            p.setBrush(color)
            p.setPen(QColor(0, 0, 0, 0))
            p.drawEllipse(40, 40, 18, 18)
            p.end()
        icon = self._icon_cache[key] = QIcon(pm)
        return icon

    # ================================================================== OverlayGUI API
    @guarded
    def on_transcript(self, ev: "TranscriptEvent") -> None:
        """Partial -> live card; final -> committed card + settle animation."""
        text = (getattr(ev, "text", "") or "").strip()
        uid = int(getattr(ev, "utterance_id", 0) or 0)
        if not getattr(ev, "is_final", False):
            if text:
                self.pill.sentence.set_partial(uid, text)
                self.pill.set_has_text(True)
            self.dock.history.set_partial(uid, text)
            return
        lang = getattr(ev, "language", None)
        ts = getattr(ev, "created_at", None)
        self.pill.sentence.commit_final(uid, text, ts)
        latency = float(getattr(ev, "latency_ms", 0.0) or 0.0)
        rtf = float(getattr(ev, "rtf", 0.0) or 0.0)
        end_to_end = float(getattr(ev, "time_to_text_ms", 0.0) or 0.0)
        diagnostics = f"Inferência local: {latency:.0f} ms · áudio {rtf:.2f}× tempo real · total {end_to_end:.0f} ms"
        self.dock.history.commit_final(uid, text, lang, ts,
                                       bool(getattr(ev, "uncertain", False)), diagnostics)
        self.pill.set_has_text(bool(self.dock.history.last_final or self.pill.sentence.last_final))
        if text and not self._listening:
            # The happy "success" pose is for a finished dictation (pause / push-to-talk). While
            # listening continuously, finals arrive every few seconds: stay on the open-eyed
            # listening pose instead of flashing closed happy eyes all the time.
            done = int(self._settings.value("stats/dictations", 0) or 0) + 1
            self._settings.setValue("stats/dictations", done)
            if done % DICTATION_MILESTONE:
                for m in self._mascots():
                    m.celebrate()
            else:
                self._mascot_react("celebrate", 2 * SUCCESS_FOR_MS)
            self._peek_island()                 # show the result briefly, then hide
        elif not text and not self._listening:
            self._mascot_react("confused")      # the dictation ended but nothing was heard
        ms = float(getattr(ev, "time_to_text_ms", 0.0) or 0.0) or float(getattr(ev, "latency_ms", 0.0) or 0.0)
        if text and ms > 0:
            self.dock.set_latency(ms)
            tip = [f"Ponta a ponta: {ms:.0f} ms"]
            for attr, fmt in (("latency_ms", "Inferência: {:.0f} ms"), ("rtf", "RTF: {:.2f}"),
                              ("audio_s", "Áudio: {:.1f} s")):
                val = getattr(ev, attr, 0) or 0
                if val:
                    tip.append(fmt.format(val))
            self.dock.latency.setToolTip("\n".join(tip))
        if lang:
            self.dock.set_language(lang)

    def _mascots(self) -> tuple[Any, ...]:
        return (self.pill.mascot, self.dock.mascot, self.dock.empty.mascot)

    def _mascot_react(self, pose: str, ms: int = REACTION_MS) -> None:
        for m in self._mascots():
            m.react(pose, ms)

    @guarded
    def on_correction_applied(self, match: Any) -> None:
        self.pill.sentence.apply_correction(match)
        self.dock.history.apply_correction(match)
        self.pill.set_has_text(bool(self.dock.history.last_final or self.pill.sentence.last_final))

    @guarded
    def on_correction_undone(self, match: Any) -> None:
        self.pill.sentence.undo_correction(match)
        self.dock.history.undo_correction(match)
        self.pill.set_has_text(bool(self.dock.history.last_final or self.pill.sentence.last_final))

    @guarded
    def on_level(self, rms: float) -> None:
        """Mic RMS (linear, 0..1) -> waveform of whichever window is up. Ignored unless listening."""
        if not self._listening:
            return
        target = self.dock if (self._visible and self._view == "docked") else self.pill
        target.wave.push_level(float(rms))
        level = rms_to_level(float(rms))
        for mascot in self._mascots():
            mascot.set_audio_level(level)

    @guarded
    def on_state(self, st: "StatusEvent") -> None:
        key = _state_key(getattr(st, "state", "ready"))
        self._apply_state(key, getattr(st, "progress", None), getattr(st, "message", "") or "",
                          getattr(st, "detail", "") or "", bool(getattr(st, "model_ready", True)),
                          str(getattr(st, "model_name", "") or ""), str(getattr(st, "switching_to", "") or ""))

    @guarded
    def set_mode(self, mode: str) -> None:
        self._mode = "typing" if str(mode).lower() == "typing" else "overlay"
        self.dock.set_mode(self._mode)

    @guarded
    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        if (str(level).lower() == "error" and self._state == "error" and self._visible
                and self._view == "docked" and str(msg) in (self._error_message, "")):
            return                                  # the banner / empty state already shows it once
        if self._visible:
            if self._view == "focus":
                self._peek_island(int(ms))
            (self.dock if self._view == "docked" else self.pill).toast(str(msg), str(level or "info"), int(ms))
        elif self.tray is not None and str(level).lower() in ("warn", "warning", "error"):
            icon = (QSystemTrayIcon.MessageIcon.Critical if str(level).lower() == "error"
                    else QSystemTrayIcon.MessageIcon.Warning)
            self.tray.showMessage("Ecoa", str(msg), icon, int(ms))

    def notify(self, msg: str, ms: int = 4000) -> None:
        """Tray balloon (works while the window is hidden)."""
        if self.tray is not None:
            self.tray.showMessage("Ecoa", str(msg), QSystemTrayIcon.MessageIcon.Information, int(ms))

    @guarded
    def show(self) -> None:
        self.setVisible(True)

    @guarded
    def hide(self) -> None:
        self.setVisible(False)

    def isVisible(self) -> bool:  # noqa: N802 - mirrors QWidget API
        return self._visible

    @guarded
    def toggle_visibility(self) -> None:
        """Peek a timed-out Focus pill; otherwise toggle Ecoa's overall visibility."""
        if self._visible and self._view == "focus" and not self.pill.isVisible():
            self._peek_island()
        else:
            self.setVisible(not self._visible)

    @guarded
    def raise_(self) -> None:
        if self._visible:
            self._window(self._view).raise_()

    @guarded
    def activateWindow(self) -> None:  # noqa: N802 - mirrors QWidget API
        if self._visible:
            self._window(self._view).activateWindow()

    @guarded
    def setVisible(self, visible: bool) -> None:  # noqa: N802 - mirrors QWidget API
        visible = bool(visible)
        changed = visible != self._visible
        self._visible = visible
        if visible:
            self._show_view(self._view)
        else:
            self._island_linger.stop()
            self._fade_out(self.dock)
            if self._state in _ISLAND_DICTATING:
                self._sync_island()             # never vanish while the mic is on: keep the pill
            else:
                self._fade_out(self.pill)
            if changed:
                self._notify_hidden_once()
        if changed:
            self.visibilityChanged.emit(visible)

    def _notify_hidden_once(self) -> None:
        """First time the window goes away: say where Ecoa is and how to bring it back."""
        if self.tray is None or self._settings.value("ui/tray_notice_shown", False, type=bool):
            return
        self._settings.setValue("ui/tray_notice_shown", True)
        combo = format_combo(self._prefs["toggle_visibility"])
        self.tray.showMessage("Ecoa", f"O Ecoa continua na bandeja — {combo} para abrir",
                              QSystemTrayIcon.MessageIcon.Information, 6000)

    # ================================================================== extra API
    @guarded
    def set_view(self, view: str) -> None:
        """Switch between the Focus pill and the docked Full view (cross-fade)."""
        view = view if view in VIEWS else "focus"
        if view == self._view:
            if self._visible:
                self._show_view(view)
            return
        old = self._window(self._view)
        self._view = view
        self._settings.setValue("view", view)
        if self._visible:
            self._fade_out(old)
            self._show_view(view)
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

    def read_aloud(self) -> None:
        """Speak the latest final text (toggle: a second call stops the voice)."""
        self._speech.toggle(self.last_text)

    @guarded
    def remove_history(self, stamps: Any) -> None:
        """Remove cards of entries the store just auto-deleted."""
        self.dock.history.remove_entries(stamps)
        self.pill.set_has_text(bool(self.dock.history.last_final or self.pill.sentence.last_final))

    @guarded
    def clear(self) -> None:
        """Clear the transcript locally (does not emit requestClear)."""
        self.pill.sentence.clear_all()
        self.pill.set_has_text(False)
        self.dock.history.clear_all()

    @guarded
    def open_settings(self, page: str = "") -> None:
        """Open Settings (optionally on a section, e.g. ``"microphone"``)."""
        page = page if isinstance(page, str) else ""
        if self._dialog is not None:
            self._dialog.raise_()
            self._dialog.activateWindow()
            if page in self._dialog._pages:
                self._dialog.show_page(page)
            return
        parent = self.dock if (self._visible and self._view == "docked") else None
        active = str(getattr(self.model_cfg, "model_size", "") or self._prefs.get("model_size") or "")
        dlg = SettingsDialog(self._prefs, parent, gpu=self.gpu_installer,
                             models=self.model_downloads, active_model=active)
        dlg.previewChanged.connect(self._on_preview)
        dlg.saved.connect(self._on_settings_saved)
        dlg.hotkeyRecording.connect(self.requestHotkeysPaused)
        dlg.checkUpdatesRequested.connect(lambda: self.check_for_updates(manual=True))
        dlg.installVersionRequested.connect(self._on_install_version)
        dlg.finished.connect(self._on_dialog_finished)
        self._dialog = dlg
        if page in dlg._pages:
            dlg.show_page(page)
        dlg.center_on(parent)
        dlg.open()                 # modal, but does not spin a nested event loop

    @guarded
    def reset_island(self) -> None:
        """Back to the default island width; peek so the user sees it."""
        self.pill.reset_island_width()
        self._peek_island()

    # ================================================================== internals
    def _window(self, view: str) -> Any:
        return self.dock if view == "docked" else self.pill

    def _show_view(self, view: str) -> None:
        if view == "focus":
            self._peek_island()
        else:
            self._fade_in(self.dock)

    def _peek_island(self, ms: int = 0) -> None:
        """Keep the island up for at least ``ms`` (a result, a toast, an explicit show)."""
        ms = ms or ISLAND_LINGER_MS
        if self._island_linger.remainingTime() < ms:
            self._island_linger.start(int(ms))
        self._sync_island()

    def _sync_island(self) -> None:
        """Focus view: the pill is up while dictating (or lingering) and hidden otherwise.

        With Ecoa hidden the pill still comes up while dictating (a hotkey started it: the
        user must see that the mic is on), but nothing else, such as loading, brings it back.
        """
        if self._visible and self._view != "focus":
            return
        holding_mouse = self._mouse_held_over_pill()
        if self._visible:
            keep_for_state = self._state in _ISLAND_ACTIVE or self._island_linger.isActive()
        else:
            keep_for_state = self._state in _ISLAND_DICTATING
        if keep_for_state or holding_mouse:
            if not self.pill.isVisible():
                self.pill.place()
            self._fade_in(self.pill)
            if holding_mouse and not keep_for_state and not self._island_linger.isActive():
                self._island_linger.start(100)
        elif self.pill.isVisible():
            self._fade_out(self.pill)
            self.pill.sentence.clear_all()       # next dictation starts on the keycap hint
            self.pill.set_has_text(False)

    def _mouse_held_over_pill(self) -> bool:
        return (self.pill.underMouse()
                and QApplication.mouseButtons() != Qt.MouseButton.NoButton)

    def _fade_in(self, win: Any) -> None:
        if not win.isVisible():
            win.setWindowOpacity(0.0)
            win.show()               # WA_ShowWithoutActivating: never steals focus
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

    def _apply_state(self, key: str, progress: float | None, message: str, detail: str,
                     model_ready: bool = True, model_name: str = "", switching_to: str = "") -> None:
        prev = self._state
        self._state = key
        self._model_ready = model_ready
        self._progress = progress
        dot_key, label = _STATE_UI.get(key, (key, key.title()))
        if key in ("listening", "speaking"):
            self._listening = True
        elif key == "processing":
            self._listening = prev in ("listening", "speaking", "processing") and self._listening
        else:
            self._listening = False
        if key == "loading" and progress is not None:
            label = f"Carregando modelo… ({int(max(0.0, min(1.0, float(progress))) * 100)}%)"
        elif key == "loading" and detail == "download":
            label = "Baixando o modelo (só na primeira vez)…"
        elif key == "ready" and not model_ready:
            label = "Em espera"

        wave_mode = "error" if key == "error" else ("active" if self._listening else "paused")
        for win in (self.pill, self.dock):
            win.wave.set_mode(wave_mode)
            win.set_listening(self._listening)
        loading = key == "loading"
        self.pill.btn_listen.setEnabled(not loading)
        self.dock.btn_listen.setEnabled(not loading)
        tooltip = " · ".join(x for x in (message, detail) if x) or label
        pill_label = "Em espera" if (key == "ready" and not model_ready) else _PILL_LABEL.get(key, label)
        if key == "loading" and progress is not None:
            short = (f"{int(max(0.0, min(1.0, float(progress))) * 100)}%",)
        elif key == "loading" and detail == "download":
            short = ("Modelo",)
        else:
            short = (pill_label, _TINY_LABEL.get(pill_label, pill_label))
        self.dock.apply_state(dot_key, label=label, short=short, tooltip=tooltip, model_ready=model_ready,
                              progress=progress, message=message)
        self.pill.apply_state(key, label=pill_label, model_ready=model_ready, progress=progress)
        self.pill.setToolTip(label if not detail else f"{label} · {detail}")

        if model_name:
            for m in self._mascots():
                m.set_gpu(model_name.endswith("cuda"))   # label is "<size> · <device>"
        if model_name or switching_to:
            if switching_to:
                pct = f" {int(progress * 100)}%" if (progress is not None and key != "loading") else ""
                self.dock.set_model_chip(f"→ {switching_to}{pct}", f"Carregando o modelo {switching_to}; "
                                         f"o atual ({model_name or '—'}) continua ativo")
            else:
                self.dock.set_model_chip(model_name)

        if self.tray is not None:
            role = {"listening": "success", "speaking": "success", "processing": "warning",
                    "loading": "warning", "error": "danger"}.get(key, "idle")
            self.tray.setIcon(self._tray_icon(role))
            self.tray.setToolTip(f"Ecoa — {label}" + (f"\n{message}" if message else ""))
        if key == "error":
            self._error_message = message
            if message and prev != "error" and not (self._visible and self._view == "docked"):
                self.toast(message, "error", 4000)
        elif prev == "error":                       # error wins while it lasts, never outlives it
            self._error_message = ""
            self.dock.toast_view.dismiss()
            self.pill.toast_view.dismiss()
        if prev in _ISLAND_ACTIVE and key not in _ISLAND_ACTIVE:
            self._peek_island()                  # e.g. "Pronto" / no speech: linger, then hide
        else:
            self._sync_island()

    @guarded
    def _toggle_meeting_mode(self, checked: bool) -> None:
        self._prefs["meeting_mode"] = bool(checked)
        self._save_prefs()
        self._set_meeting_view(bool(checked))
        self.requestSettings.emit({k: self._prefs.get(k) for k in PREF_KEYS})
        self.toast("Modo reunião ativado" if checked else "Modo reunião desativado",
                   "success" if checked else "info", 1800)

    def _set_meeting_view(self, enabled: bool) -> None:
        self.dock.history.retain_until_clear = enabled
        if enabled:
            if not self._settings.contains("meeting/previous_view"):
                self._settings.setValue("meeting/previous_view", self._view)
            self.set_view("docked")
            self.show()
            return
        previous = str(self._settings.value("meeting/previous_view", "docked") or "docked")
        self._settings.remove("meeting/previous_view")
        if previous in VIEWS and self._view == "docked":
            self.set_view(previous)

    def _refresh_menu(self) -> None:
        self._act_visible.setText(("Ocultar o Ecoa" if self._visible else "Mostrar o Ecoa")
                                  + f"\t{format_combo(self._prefs['toggle_visibility'])}")
        self._act_listen.setText(("Pausar" if self._listening else "Começar a ouvir")
                                 + f"\t{format_combo(self._prefs['toggle_listen'])}")
        self._act_listen.setEnabled(self._state != "loading")
        self._act_mode.setText("Alternar para overlay" if self._mode == "typing" else "Alternar para digitação")
        self._act_meeting.setChecked(bool(self._prefs.get("meeting_mode", False)))
        self._act_meeting.setText("Modo reunião\t" + ("Ativado" if self._prefs.get("meeting_mode", False) else "Desativado"))
        self._act_focus.setChecked(self._view == "focus")
        self._act_docked.setChecked(self._view == "docked")
        for actions in (self._anchor_actions, self._quick_anchor_actions):
            for anchor, act in actions.items():
                act.setChecked(anchor == self.dock.anchor)
        for actions in (self._pill_position_actions, self._quick_pill_position_actions):
            for position, act in actions.items():
                act.setChecked(position == self.pill._position)
        self._act_copy.setEnabled(bool(self.last_text))
        meeting = bool(self._prefs.get("meeting_mode", False))
        has_entries = bool(self.dock.history.finals)
        for action in (self._act_summary, self._act_export_txt, self._act_export_md,
                       self._act_export_srt):
            action.setVisible(meeting)
            action.setEnabled(meeting and has_entries)
        info = self.updates.info
        self._act_update.setText(f"Instalar a versão {info.version}…" if info is not None
                                 else "Verificar atualizações")
        self._act_update.setEnabled(not self.updates.checking)

    @guarded
    def _set_pill_position(self, position: str) -> None:
        self._prefs["island_position"] = position
        self.pill.set_position(position)
        self._save_prefs()
        self._refresh_menu()

    @guarded
    def _popup_menu(self, global_pos: Any) -> None:
        self.menu.popup(global_pos)

    @guarded
    def _popup_position_menu(self, global_pos: Any) -> None:
        self._refresh_menu()
        self._overflow_sep.setVisible(any(a.isVisible() for a in self.dock.overflow_actions))
        self._quick_positions_menu.popup(global_pos)

    @guarded
    def _on_clear(self) -> None:
        self.clear()
        self.requestClear.emit()

    @guarded
    def _confirm_meeting_summary(self) -> None:
        from ecoa.application.meeting import export_text
        transcript = export_text(self.dock.history.export_entries)
        if not transcript:
            return
        answer = QMessageBox.question(
            self.dock, "Resumo da reunião",
            "O Ecoa enviará somente o texto confirmado da reunião à Anthropic para gerar um resumo.\n\n"
            "Nenhum áudio será enviado. Continuar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.requestMeetingSummary.emit(transcript)
            self.toast("Gerando resumo da reunião…", "info")

    @guarded
    def _export_meeting(self, fmt: str) -> None:
        from ecoa.application.meeting import export_markdown, export_srt, export_text
        entries = self.dock.history.export_entries
        if not entries:
            return
        name, file_filter, render = {
            "md": ("reuniao.md", "Markdown (*.md)", export_markdown),
            "srt": ("reuniao.srt", "Legenda SubRip (*.srt)", export_srt),
        }.get(fmt, ("reuniao.txt", "Texto (*.txt)", export_text))
        answer = QMessageBox.question(
            self.dock, "Exportar reunião localmente",
            "Exportar somente o texto final confirmado para um arquivo neste dispositivo?\n"
            "Nenhum áudio será incluído ou enviado.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        path, _selected = QFileDialog.getSaveFileName(
            self.dock, "Exportar reunião localmente", name, file_filter,
        )
        if not path:
            return
        from pathlib import Path
        try:
            Path(path).write_text(render(entries), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self.dock, "Falha ao exportar", f"Não foi possível salvar o arquivo local: {exc}")
            return
        self.toast("Reunião exportada localmente", "success")

    @guarded
    def show_meeting_summary(self, result: object) -> None:
        summary, error = result if isinstance(result, tuple) else (str(result), "")
        if error:
            QMessageBox.warning(self.dock, "Resumo indisponível", error)
        else:
            QMessageBox.information(self.dock, "Resumo da reunião", str(summary))

    # ------------------------------------------------------------------ tray
    @guarded
    def _on_tray_activated(self, reason: Any) -> None:
        """Click toggles the window; double-click opens the Full view (cancels the toggle)."""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._tray_click.start(QApplication.doubleClickInterval() + 20)
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._tray_click.stop()
            self.set_view("docked")
            self.show()

    @guarded
    def _tray_single_click(self) -> None:
        self.toggle_visibility()

    @guarded
    def _on_tray_message_clicked(self) -> None:
        if self._update_balloon:                 # only the "nova versão" balloon opens the card
            self._update_balloon = False
            self._show_update_card()

    # ------------------------------------------------------------------ gpu hint
    @guarded
    def show_gpu_hint(self, kind: str) -> None:
        """Friendly NVIDIA-acceleration card (``"auto"``: once-ish, dismissible; ``"cuda"``: actionable)."""
        kind = str(kind)
        if not gpu_hint.should_show(self._settings, kind):
            return
        gpu_hint.mark_shown(self._settings, kind)
        self.dock.gpu_hint.show_hint(kind)
        if self._visible and self._view == "focus":
            self.toast("Sua placa NVIDIA pode acelerar o Ecoa — veja a visão completa", "info", 5000)

    # ------------------------------------------------------------------ updates
    def start_update_check_soon(self, delay_ms: int = 8000) -> bool:
        """Automatic check at startup (installed build only, unless ECOA_UPDATE_CHECK=1)."""
        from ecoa.infrastructure import updater
        if not updater.updates_supported() or not self._prefs.get("auto_update_check", True):
            log.info("update check at startup: off")
            return False
        QTimer.singleShot(int(delay_ms), lambda: self.updates.check(manual=False))
        return True

    @guarded
    def check_for_updates(self, manual: bool = True) -> None:
        from ecoa.infrastructure import updater
        if not updater.updates_supported():
            self.toast("As atualizações automáticas valem para o Ecoa instalado", "info", 3500)
            return
        if self.updates.check(manual=manual) and manual:
            self.toast("Procurando atualizações…", "info", 1500)

    @guarded
    def _on_update_action(self) -> None:
        if self.updates.info is not None:
            self._show_update_card()
        else:
            self.check_for_updates(manual=True)

    def _show_update_card(self) -> None:
        notice = self.dock.update_notice
        if notice.state == "hidden" and self.updates.info is not None:
            if self.updates.installer is not None:
                notice.show_ready()
            else:
                notice.show_available(self.updates.info.version)
        self.set_view("docked")
        self.show()

    @guarded
    def _on_update_available(self, info: Any) -> None:
        msg = f"Nova versão {info.version} disponível"
        self.dock.update_notice.show_available(info.version)
        if self._visible and self._view == "focus":
            self.toast(f"{msg} — abra a visão completa", "info", 6000)
        if self.tray is not None:
            self._update_balloon = True
            self.tray.showMessage("Ecoa", f"{msg}. Clique para ver.",
                                  QSystemTrayIcon.MessageIcon.Information, 8000)

    @guarded
    def _on_up_to_date(self, manual: bool) -> None:
        if manual:
            from ecoa import __version__
            self.toast(f"O Ecoa está atualizado ({__version__})", "success", 2500)

    @guarded
    def _on_update_check_failed(self, message: str, manual: bool) -> None:
        if manual:
            self.toast(message or "Não foi possível verificar atualizações", "warn", 3500)

    @guarded
    def _on_update_install(self) -> None:
        if self.updates.downloading:
            return
        self.dock.update_notice.show_progress(0.0)   # before: a fast download may finish inside
        self.updates.download()

    @guarded
    def _on_install_version(self, info: Any) -> None:
        """A past release picked on the About page: download it through the verified flow."""
        if self.updates.downloading:
            return
        self.dock.update_notice.version = str(info.version)
        self.dock.update_notice.show_progress(0.0)
        self.updates.install_version(info)

    @guarded
    def _on_update_skip(self) -> None:
        info = self.updates.info
        if info is not None:
            self.updates.skip(info.version)
            self.toast(f"Versão {info.version} ignorada", "info", 2000)

    @guarded
    def _on_update_failed(self, message: str) -> None:
        self.dock.update_notice.show_error(message)
        if not (self._visible and self._view == "docked"):
            self.toast(message, "warn", 4000)

    @guarded
    def _open_release_notes(self) -> None:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        from ecoa.infrastructure import updater
        info = self.updates.info
        url = info.page_url if info is not None else updater.RELEASES_URL
        if updater.is_allowed_url(url):
            QDesktopServices.openUrl(QUrl(url))

    @guarded
    def _on_update_restart(self) -> None:
        """Confirmed "Instalar e reiniciar": start the installer, then let main quit Ecoa."""
        if self.updates.install():
            log.info("installer started; quitting Ecoa for the update")
            self.requestQuitForUpdate.emit()

    # ------------------------------------------------------------------ settings
    @guarded
    def _on_preview(self, values: Any) -> None:
        """Live preview from the dialog (opacity / theme / accent) - not persisted."""
        merged = dict(self._prefs)
        merged.update({k: v for k, v in dict(values).items() if v is not None})
        apply_theme(self._theme_from(merged))
        if "island_position" in values:
            self.pill.set_position(str(values["island_position"]), save=False)

    @guarded
    def _on_settings_saved(self, values: Any) -> None:
        vals = dict(values)
        backdrop_changed = bool(vals.get("native_backdrop")) != bool(self._prefs.get("native_backdrop"))
        meeting_mode_changed = ("meeting_mode" in vals and
                                bool(vals["meeting_mode"]) != bool(self._prefs.get("meeting_mode")))
        self._prefs.update(vals)
        self._save_prefs()
        if meeting_mode_changed:
            self._set_meeting_view(bool(self._prefs["meeting_mode"]))
        self.pill.set_position(str(self._prefs["island_position"]))
        apply_theme(self._theme_from(self._prefs))
        self._sync_hotkey_hints()
        self.dock.set_native_backdrop(bool(self._prefs["native_backdrop"]))
        self.requestSettings.emit({k: self._prefs.get(k) for k in PREF_KEYS})
        self.toast("Configurações salvas", "success", 1800)
        if backdrop_changed:
            self.toast("Reabra o Ecoa para aplicar o desfoque nativo", "info", 3500)

    @guarded
    def _on_dialog_finished(self, _result: int) -> None:
        self.requestHotkeysPaused.emit(False)      # closing mid-recording must not leave them muted
        if self._dialog is not None:
            self._dialog.deleteLater()
        self._dialog = None

    @guarded
    def _on_model_download_finished(self, model_id: str, error: str) -> None:
        from ecoa.infrastructure.model_catalog import find_spec
        spec = find_spec(model_id)
        name = spec.name if spec else model_id
        if not error:
            self.toast(f"{name} baixado — selecione e salve para usar", "success", 3000)
        elif error != "cancelled":
            self.toast(f"Falha ao baixar {name}", "error", 4000)

    @guarded
    def _on_gpu_finished(self, error: str) -> None:
        if error:
            self.toast("Não foi possível baixar a aceleração NVIDIA", "error", 4000)
            return
        self.toast("Aceleração NVIDIA instalada — recarregando o modelo…", "success", 4000)
        self.requestGpuReload.emit()

    @guarded
    def _on_about_to_quit(self) -> None:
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
