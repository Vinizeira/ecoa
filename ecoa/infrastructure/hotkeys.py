"""
Global hotkeys for Ecoa, built on a single ``pynput.keyboard.Listener``.

Why one Listener instead of ``keyboard.GlobalHotKeys``: push-to-talk needs to
know when the combo is *released*, which GlobalHotKeys does not report. Running
one listener for everything also avoids installing several OS keyboard hooks.

Behaviour
---------
* Combos use pynput's syntax (``"<ctrl>+<alt>+l"``) and are parsed with
  ``keyboard.HotKey.parse``. Every key event goes through
  ``listener.canonical`` so left/right modifiers (ctrl_l/ctrl_r) match ``<ctrl>``.
* Push-to-talk fires ``ptt_press`` once when every key of the combo is held and
  ``ptt_release`` as soon as any of them is released. OS key auto-repeat does
  not re-fire it.
* Toggles fire when the combo is completed (the last missing key goes down),
  at most once per hold and at most once per 300 ms (debounce).
* Callbacks run on one dispatch thread, in order, never on the pynput hook
  thread: Windows drops key events, and after repeated timeouts silently removes
  the hook, when a low-level hook callback is slow (opening the mic is).
  Exceptions are caught and logged, so the dispatch thread never dies.

Platform notes
--------------
* Windows / macOS: works out of the box (macOS needs the Accessibility /
  Input Monitoring permission for the terminal or app bundle).
* Linux X11: works (pynput uses Xlib/XRecord).
* Linux **Wayland**: global key capture is deliberately blocked by the
  compositor. pynput only sees keys typed into XWayland windows, so hotkeys
  are unreliable or dead under native Wayland apps. Workarounds: run an X11
  session, or bind the compositor's own shortcut (GNOME/KDE settings) to a
  command that signals the app.
"""
from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
from typing import Any, Callable

from ecoa.application.settings import HotkeyConfig

try:  # guarded: the module must import on machines without pynput / without a display
    from pynput import keyboard as _kb  # type: ignore[import-not-found]

    _IMPORT_ERROR: Exception | None = None
except Exception as exc:  # ImportError, or Xlib failing without $DISPLAY
    _kb = None
    _IMPORT_ERROR = exc

log = logging.getLogger(__name__)

ACTIONS = ("toggle_listen", "toggle_mode", "toggle_visibility", "read_aloud", "ptt_press", "ptt_release")
_TOGGLES = ("toggle_listen", "toggle_mode", "toggle_visibility", "read_aloud")
DEBOUNCE_S = 0.3


class HotkeyManager:
    """Dispatches global key combos to registered callbacks."""

    def __init__(self, cfg: HotkeyConfig) -> None:
        self.cfg = cfg
        self._callbacks: dict[str, list[Callable[[], None]]] = {a: [] for a in ACTIONS}
        self._listener: Any = None
        self._lock = threading.Lock()          # guards key state (stop() runs on another thread)
        self._pressed: set[Any] = set()        # canonical keys currently held
        self._ptt_keys: frozenset[Any] = frozenset()
        self._ptt_active = False
        self._paused = False                   # Settings is recording a new combo
        self._toggle_keys: dict[str, frozenset[Any]] = {}
        self._toggle_armed: dict[str, bool] = {}   # False while a fired combo is still held
        self._last_fire: dict[str, float] = {}
        self._actions: queue.Queue[str | None] = queue.Queue()
        self._dispatcher: threading.Thread | None = None

    # ------------------------------------------------------------------ API
    def on(self, action: str, callback: Callable[[], None]) -> None:
        """Register `callback` for `action` (see ACTIONS). Several per action are allowed."""
        if action not in self._callbacks:
            raise ValueError(f"unknown hotkey action {action!r}; expected one of {ACTIONS}")
        self._callbacks[action].append(callback)

    def start(self) -> None:
        """Parse the combos and start the global listener (idempotent)."""
        if _kb is None:
            raise RuntimeError(
                "Global hotkeys need the 'pynput' package (and an X11 display on Linux): "
                f"{_IMPORT_ERROR}"
            )
        if self._listener is not None:
            return
        if sys.platform.startswith("linux") and os.environ.get("WAYLAND_DISPLAY"):
            log.warning("Wayland session detected: global hotkeys only work while an "
                        "XWayland window has focus (compositor restriction).")

        # Create the listener first: its canonical() is applied to the parsed
        # combos too, so both sides of every comparison use the same key form
        # (e.g. Key.space canonicalises to a vk-based KeyCode).
        self._listener = _kb.Listener(on_press=self._on_press, on_release=self._on_release)
        self._listener.daemon = True
        self._apply_config()
        if self._dispatcher is None:
            self._dispatcher = threading.Thread(target=self._dispatch, name="hotkey-actions", daemon=True)
            self._dispatcher.start()
        self._listener.start()
        log.info("hotkeys active: ptt=%s %s", self.cfg.push_to_talk,
                 {a: getattr(self.cfg, a) for a in self._toggle_keys})

    def reload(self) -> None:
        """Re-read ``self.cfg`` and re-register every combo live (no listener restart).

        Called after the user edits shortcuts in Settings. A held push-to-talk is
        released first so recording cannot get stuck on the old combo.
        """
        if self._listener is None:
            return
        with self._lock:
            fire_release = self._ptt_active
            self._ptt_active = False
        if fire_release:
            self._fire("ptt_release")
        self._apply_config()
        log.info("hotkeys re-registered: ptt=%s %s", self.cfg.push_to_talk,
                 {a: getattr(self.cfg, a) for a in self._toggle_keys})

    def pause(self, paused: bool) -> None:
        """Ignore every key while Settings records a new combo.

        Without it the recorder shares the keyboard with the live listener: pressing the old
        (or any active) combo hides the window / starts dictation mid-recording.
        """
        with self._lock:
            self._paused = paused
            fire_release = self._ptt_active
            self._ptt_active = False
            self._pressed.clear()
            self._toggle_armed = {a: True for a in self._toggle_keys}
        if paused and fire_release:
            self._fire("ptt_release")

    def _apply_config(self) -> None:
        with self._lock:
            self._ptt_keys = self._parse(self.cfg.push_to_talk, "push_to_talk")
            self._toggle_keys = {}
            for action in _TOGGLES:
                keys = self._parse(getattr(self.cfg, action), action)
                if keys:
                    self._toggle_keys[action] = keys
            self._toggle_armed = {a: True for a in self._toggle_keys}
            self._pressed.clear()
            self._ptt_active = False

    def stop(self) -> None:
        """Stop the listener. A held push-to-talk is released so recording cannot get stuck."""
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                log.exception("error stopping hotkey listener")
        with self._lock:
            fire_release = self._ptt_active
            self._ptt_active = False
            self._pressed.clear()
        if fire_release:
            self._fire("ptt_release")
        dispatcher, self._dispatcher = self._dispatcher, None
        if dispatcher is not None:
            self._actions.put(None)
            dispatcher.join(timeout=2)

    def wait_idle(self) -> None:
        """Block until every queued action has run (tests, shutdown ordering)."""
        self._actions.join()

    # ------------------------------------------------------------------ parsing
    def _parse(self, combo: str | None, name: str) -> frozenset[Any]:
        if not combo:
            return frozenset()
        try:
            keys = frozenset(self._canonical(k) for k in _kb.HotKey.parse(combo))
        except Exception as exc:  # ValueError for bad syntax / unknown key names
            log.error("invalid hotkey %s=%r ignored: %s", name, combo, exc)
            return frozenset()
        return keys

    def _canonical(self, key: Any) -> Any:
        listener = self._listener
        if listener is not None:
            try:
                key = listener.canonical(key)
            except Exception:
                pass
        return _normalize(key)

    # ------------------------------------------------------------------ events
    def _on_press(self, key: Any) -> None:
        try:
            k = self._canonical(key)
            to_fire: list[str] = []
            with self._lock:
                if self._paused:
                    return
                self._pressed.add(k)
                if self._ptt_keys and not self._ptt_active and self._ptt_keys <= self._pressed:
                    self._ptt_active = True
                    to_fire.append("ptt_press")
                now = time.monotonic()
                for action, keys in self._toggle_keys.items():
                    # Completion = the key just pressed belongs to the combo and
                    # now the whole combo is held. `armed` blocks auto-repeat.
                    if k in keys and keys <= self._pressed and self._toggle_armed[action]:
                        self._toggle_armed[action] = False
                        if now - self._last_fire.get(action, 0.0) >= DEBOUNCE_S:
                            self._last_fire[action] = now
                            to_fire.append(action)
            # Callbacks run outside the lock so they may call back into us.
            for action in to_fire:
                self._fire(action)
        except Exception:
            log.exception("hotkey press handler failed")

    def _on_release(self, key: Any) -> None:
        try:
            k = self._canonical(key)
            fire_release = False
            with self._lock:
                if self._paused:
                    return
                self._pressed.discard(k)
                if self._ptt_active and k in self._ptt_keys:
                    self._ptt_active = False
                    fire_release = True
                for action, keys in self._toggle_keys.items():
                    if k in keys:
                        self._toggle_armed[action] = True
            if fire_release:
                self._fire("ptt_release")
        except Exception:
            log.exception("hotkey release handler failed")

    def _fire(self, action: str) -> None:
        """Queue `action` for the dispatch thread; returns at once (see module notes)."""
        log.debug("hotkey action: %s", action)
        if self._dispatcher is None:          # stopped / never started: nothing would drain the queue
            self._run(action)
        else:
            self._actions.put(action)

    def _dispatch(self) -> None:
        while True:
            action = self._actions.get()
            try:
                if action is None:
                    return
                self._run(action)
            finally:
                self._actions.task_done()

    def _run(self, action: str) -> None:
        for cb in list(self._callbacks.get(action, ())):
            try:
                cb()
            except Exception:
                log.exception("hotkey callback for %r raised", action)


def _normalize(key: Any) -> Any:
    """Map platform quirks onto the keys produced by ``HotKey.parse``.

    On Windows, a letter typed while Ctrl is held arrives as a control
    character (Ctrl+L -> '\\x0c') or with ``char=None`` and only a virtual-key
    code. Both are mapped back to the plain lowercase character so that
    ``"<ctrl>+<alt>+l"`` matches.
    """
    if _kb is None or not isinstance(key, _kb.KeyCode):
        return key
    vk = getattr(key, "vk", None)
    if sys.platform == "win32" and vk is not None and (0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39):
        # A-Z / 0-9 virtual-key codes are layout independent; prefer them over
        # `char`, which Ctrl/AltGr can turn into a control code or a symbol.
        return _kb.KeyCode.from_char(chr(vk).lower())
    char = key.char
    if char is not None:
        if len(char) == 1 and 1 <= ord(char) <= 26:     # Ctrl+A..Ctrl+Z control codes
            return _kb.KeyCode.from_char(chr(ord(char) + 96))
        return _kb.KeyCode.from_char(char.lower())
    return key


# ===================================================================== pure helpers (no pynput)
# Used by the Settings recorder: they work without a keyboard backend so the UI can
# validate a combo the user just pressed before it is ever registered.
_MODS = {"<ctrl>": "Ctrl", "<alt>": "Alt", "<shift>": "Shift", "<cmd>": "Win"}
_MOD_ORDER = ("<ctrl>", "<alt>", "<shift>", "<cmd>")
_KEY_LABELS = {"<space>": "Espaço", "<enter>": "Enter", "<esc>": "Esc", "<tab>": "Tab",
               "<backspace>": "Backspace", "<delete>": "Delete", "<up>": "↑", "<down>": "↓",
               "<left>": "←", "<right>": "→", "<home>": "Home", "<end>": "End",
               "<page_up>": "PgUp", "<page_down>": "PgDn", "<insert>": "Insert"}
#: Combos Windows (or nearly every app) owns: registering them would fight the system.
RESERVED_COMBOS = frozenset({
    "<ctrl>+<alt>+<delete>", "<alt>+<tab>", "<alt>+<f4>", "<ctrl>+<esc>", "<alt>+<esc>",
    "<cmd>+l", "<cmd>+d", "<cmd>+r", "<cmd>+e", "<cmd>+<tab>", "<ctrl>+<shift>+<esc>",
})
#: Single letters that nearly every app binds to Ctrl+<letter> (copy, paste, find...).
_COMMON_CTRL_LETTERS = frozenset("acvxzyfsnopwtrelqdbiugkhjm")


def split_combo(combo: str) -> tuple[list[str], str]:
    """``'<ctrl>+<alt>+l'`` -> (``['<ctrl>', '<alt>']``, ``'l'``). Key is '' if there is none."""
    value = (combo or "").strip().lower()
    if value == "+":
        return [], "+"
    plus_key = value.endswith("++")
    if plus_key:
        value = value[:-1]
    parts = [p.strip() for p in value.split("+") if p.strip()]
    mods = [m for m in _MOD_ORDER if m in parts]
    keys = [p for p in parts if p not in _MODS]
    return mods, ("+" if plus_key else (keys[0] if keys else ""))


def combo_labels(combo: str) -> list[str]:
    """Human labels for keycap chips: ``['Ctrl', 'Alt', 'L']``."""
    mods, key = split_combo(combo)
    labels = [_MODS[m] for m in mods]
    if key:
        labels.append(_KEY_LABELS.get(key, key.strip("<>").upper() if key.startswith("<") else key.upper()))
    return labels


def format_combo(combo: str) -> str:
    """``'<ctrl>+<alt>+e'`` -> ``'Ctrl+Alt+E'``."""
    return "+".join(combo_labels(combo))


def canonical_combo(combo: str) -> str:
    mods, key = split_combo(combo)
    return "+".join(mods + ([key] if key else []))


def validate_combo(combo: str, label: str, others: dict[str, str]) -> tuple[str | None, str | None]:
    """Check a recorded combo. Returns ``(error, warning)``; ``error`` blocks saving.

    * rejects empty / modifier-only combos,
    * rejects Shift+<key> without Ctrl/Alt/Win (types capital letters),
    * rejects combos reserved by Windows,
    * rejects a combo already used by another Ecoa action (or nested inside one),
    * *warns* when there is no Alt/Win: Ctrl+<letter> collides with common app shortcuts.
    """
    mods, key = split_combo(combo)
    if not key:
        return "Escolha uma tecla além dos modificadores (Ctrl, Alt…).", None
    if mods and not ({"<ctrl>", "<alt>", "<cmd>"} & set(mods)):
        return "Use Ctrl, Alt ou Win junto com a tecla (Shift sozinho digitaria letras).", None
    canon = canonical_combo(combo)
    if canon in RESERVED_COMBOS:
        return f"{format_combo(canon)} é reservado pelo Windows.", None
    mine = set(mods) | {key}
    for other_label, other in others.items():
        if not other:
            continue
        theirs = set(split_combo(other)[0]) | {split_combo(other)[1]}
        if canonical_combo(other) == canon:
            return f"Esse atalho já é usado em “{other_label}”.", None
        if mine < theirs or theirs < mine:
            return f"Conflita com “{other_label}” ({format_combo(other)}): um contém o outro.", None
    warning = None
    if not mods:
        warning = "Uma tecla simples também pode acionar o atalho enquanto você digita."
    elif "<alt>" not in mods and "<cmd>" not in mods:
        common = key in _COMMON_CTRL_LETTERS and "<ctrl>" in mods and "<shift>" not in mods
        warning = (f"{format_combo(canon)} é usado por muitos apps"
                   + (" (copiar, colar, buscar…)" if common else "")
                   + ". Incluir Alt evita conflitos.")
    return None, warning
