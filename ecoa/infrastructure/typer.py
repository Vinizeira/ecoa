"""
Inject transcribed text into whatever application currently has keyboard focus.

`TextTyper` owns a daemon worker thread fed by a queue, so callers (the
inference thread) never block on clipboard or keyboard I/O.

Two methods are supported:

* ``"paste"`` (default, fast): save the current clipboard, put the text on it,
  send Ctrl+V (Cmd+V on macOS) and restore the previous clipboard ~150 ms
  later. Works for any length and any script (accents, CJK, emoji) in one shot.
  Limitation: only *text* clipboard content is preserved; an image or file list
  on the clipboard is replaced by the dictated text.
* ``"type"``: synthesise keystrokes with ``pynput.keyboard.Controller.type`` in
  small chunks. Slower, but works in apps that block pasting (some terminals,
  remote desktops, password-style fields).

If no clipboard backend is available, ``"paste"`` silently degrades to ``"type"``.

Smart spacing: consecutive finals are dictated as separate utterances, so a
space is inserted between them unless the new text starts with punctuation.
After 30 s of inactivity the user has probably moved the cursor elsewhere, so
the spacing state resets. See :func:`smart_spacing` (pure, unit-tested).
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

IDLE_RESET_S = 30.0          # forget the previous final after this much silence
PASTE_RESTORE_DELAY_S = 0.15  # time the target app gets to read the clipboard
CLIPBOARD_SETTLE_S = 0.03     # let clipboard owners/listeners see the new data
LONG_TEXT_CHARS = 300         # longer finals are typed, not pasted (a late paste target lost them)
TYPE_CHUNK_CHARS = 40
TYPE_CHUNK_PAUSE_S = 0.01

# Characters that attach to the previous word, so no space goes before them.
_NO_SPACE_BEFORE = set(".,;:!?…)]}%'\"»”’") | {"、", "。", "，", "！", "？"}

_SENTINEL = object()


# ====================================================================== spacing
def smart_spacing(
    text: str,
    previous: str | None,
    idle_s: float,
    idle_reset_s: float = IDLE_RESET_S,
) -> str:
    """Return `text`, prefixed with a space when it continues a previous final.

    A space is added when all of these hold:
      * there is a previous typed final, typed less than `idle_reset_s` ago;
      * that previous text did not end with whitespace;
      * the new text does not start with whitespace or attaching punctuation.
    """
    if not text or not previous or idle_s >= idle_reset_s:
        return text
    if previous[-1].isspace() or text[0].isspace() or text[0] in _NO_SPACE_BEFORE:
        return text
    return " " + text


# ==================================================================== clipboard
class _Clipboard:
    """Text clipboard access with the best backend available on this machine.

    Backend order: pyperclip (if installed) -> native Win32 via ctypes on
    Windows -> pbcopy/pbpaste on macOS -> wl-copy/wl-paste (Wayland), xclip,
    xsel on Linux. ``available`` is False when none works.
    """

    def __init__(self) -> None:
        self.backend = "none"
        self._get: Optional[Callable[[], Optional[str]]] = None
        self._set: Optional[Callable[[str], bool]] = None
        try:
            import pyperclip  # type: ignore[import-not-found]

            def _pp_get() -> Optional[str]:
                return pyperclip.paste()

            def _pp_set(t: str) -> bool:
                pyperclip.copy(t)
                return True

            self._get, self._set, self.backend = _pp_get, _pp_set, "pyperclip"
            return
        except Exception:  # ImportError, or pyperclip lacking a backend
            pass
        if sys.platform == "win32":
            self._get, self._set, self.backend = _win_get, _win_set, "win32"
        elif sys.platform == "darwin":
            if shutil.which("pbcopy") and shutil.which("pbpaste"):
                self._cmd(["pbpaste"], ["pbcopy"], "pbcopy")
        else:
            if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy") and shutil.which("wl-paste"):
                self._cmd(["wl-paste", "--no-newline"], ["wl-copy"], "wl-clipboard")
            elif shutil.which("xclip"):
                self._cmd(["xclip", "-selection", "clipboard", "-o"],
                          ["xclip", "-selection", "clipboard", "-i"], "xclip")
            elif shutil.which("xsel"):
                self._cmd(["xsel", "--clipboard", "--output"],
                          ["xsel", "--clipboard", "--input"], "xsel")

    def _cmd(self, get_cmd: list[str], set_cmd: list[str], name: str) -> None:
        def _get() -> Optional[str]:
            r = subprocess.run(get_cmd, capture_output=True, timeout=2)
            # non-zero usually means "clipboard empty / not text"
            return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None

        def _set(t: str) -> bool:
            # xclip/wl-copy fork a background owner process that keeps serving
            # the selection, so run() returns as soon as the data is handed over.
            r = subprocess.run(set_cmd, input=t.encode("utf-8"), timeout=2,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return r.returncode == 0

        self._get, self._set, self.backend = _get, _set, name

    @property
    def available(self) -> bool:
        return self._set is not None

    def get(self) -> Optional[str]:
        """Current clipboard text, or None if empty / non-text / unreadable."""
        if self._get is None:
            return None
        try:
            return self._get()
        except Exception as exc:
            log.debug("clipboard read failed (%s): %s", self.backend, exc)
            return None

    def set(self, text: str) -> bool:
        if self._set is None:
            return False
        try:
            return bool(self._set(text))
        except Exception as exc:
            log.warning("clipboard write failed (%s): %s", self.backend, exc)
            return False


# ---------------------------------------------------------------- Win32 helpers
# Declared lazily-safe: these functions are only *called* on Windows. argtypes /
# restype must be set explicitly, otherwise ctypes truncates 64-bit handles.
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_win_api: Optional[tuple[Any, Any]] = None


def _win() -> tuple[Any, Any]:
    global _win_api
    if _win_api is None:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL
        _win_api = (user32, kernel32)
    return _win_api


def _win_open(user32: Any) -> bool:
    # Another process (clipboard managers, the app we just pasted into) may hold
    # the clipboard briefly, so retry for up to ~250 ms.
    for _ in range(25):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.01)
    return False


def _win_get() -> Optional[str]:
    user32, kernel32 = _win()
    if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        return None
    if not _win_open(user32):
        return None
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _win_set(text: str) -> bool:
    user32, kernel32 = _win()
    data = text.encode("utf-16-le") + b"\x00\x00"
    if not _win_open(user32):
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)  # ownership only transfers on success
            return False
        return True
    finally:
        user32.CloseClipboard()


# ======================================================================== typer
def _foreground_window() -> int | None:
    """Handle of the window that has the keyboard focus (Windows only, else None)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow()) or None  # type: ignore[attr-defined]
    except Exception:
        return None


class TextTyper:
    """Types or pastes text into the focused window from its own worker thread."""

    def __init__(self, method: str = "paste",
                 on_error: Callable[[str], None] | None = None) -> None:
        if method not in ("paste", "type"):
            log.warning("unknown typing method %r, using 'paste'", method)
            method = "paste"
        self.method = method
        self._on_error = on_error
        self._q: "queue.Queue[object]" = queue.Queue()
        self._partial_queue_lock = threading.Lock()
        self._pending_partials: dict[int, str] = {}
        self._queued_partials: set[int] = set()
        self._clipboard: Optional[_Clipboard] = None  # created on the worker thread
        self._kb: Any = None                           # pynput.keyboard module
        self._ctl: Any = None                          # pynput Controller
        self._init_failed = False
        self._last_text: str | None = None
        self._last_time = 0.0
        self._live_utterance: int | None = None
        self._live_text = ""
        self._live_prefix = ""
        self._live_hwnd: int | None = None       # window that had focus when the live text began
        self._abandoned: int | None = None       # utterance whose live typing was stopped
        self._thread = threading.Thread(target=self._run, name="TextTyper", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ API
    def type_text(self, text: str) -> None:
        """Queue `text` for injection. Never blocks."""
        if text and text.strip():
            self._q.put(text)

    def update_partial(self, utterance_id: int, text: str) -> None:
        """Incrementally update the provisional text for the focused typing target."""
        uid, value = int(utterance_id), str(text or "")
        with self._partial_queue_lock:
            self._pending_partials[uid] = value
            if uid not in self._queued_partials:
                self._queued_partials.add(uid)
                self._q.put(("partial", uid))

    def finalize_partial(self, utterance_id: int, text: str) -> None:
        """Replace a provisional utterance with its final transcript exactly once."""
        uid, value = int(utterance_id), str(text or "")
        with self._partial_queue_lock:
            self._pending_partials.pop(uid, None)
            self._q.put(("final", uid, value))

    def stop(self) -> None:
        """Finish pending text and stop the worker (waits up to 2 s)."""
        if self._thread.is_alive():
            self._q.put(_SENTINEL)
            self._thread.join(timeout=2.0)

    def reset_spacing(self) -> None:
        """Forget the previous final, e.g. when the user changes window/field."""
        self._last_text = None

    # ------------------------------------------------------------------ worker
    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is _SENTINEL:
                return
            try:
                if isinstance(item, tuple) and len(item) == 2 and item[0] == "partial":
                    text = self._take_partial(item[1])
                    if text is not None:
                        self._update_partial(item[1], text)
                elif isinstance(item, tuple) and len(item) == 3 and item[0] == "final":
                    self._finalize_partial(item[1], item[2])
                else:
                    self._inject(str(item))
            except Exception as exc:  # never let the worker die
                log.exception("text injection failed")
                self._report(f"Typing failed: {exc}")

    def _take_partial(self, utterance_id: int) -> str | None:
        with self._partial_queue_lock:
            self._queued_partials.discard(utterance_id)
            return self._pending_partials.pop(utterance_id, None)

    def _ensure_backend(self) -> bool:
        if self._ctl is not None:
            return True
        if self._init_failed:
            return False
        try:
            from pynput import keyboard  # type: ignore[import-not-found]

            self._kb = keyboard
            self._ctl = keyboard.Controller()
        except Exception as exc:  # ImportError, or no X display on Linux
            self._init_failed = True
            log.error("pynput unavailable, cannot type text: %s", exc)
            self._report("Typing unavailable: install 'pynput' (and run under X11 on Linux).")
            return False
        self._clipboard = _Clipboard()
        log.info("text typer ready (method=%s, clipboard=%s)", self.method, self._clipboard.backend)
        return True

    def _inject(self, text: str) -> None:
        if not self._ensure_backend():
            return
        now = time.monotonic()
        out = smart_spacing(text, self._last_text, now - self._last_time)
        # The push-to-talk combo (e.g. Ctrl+Alt+Space) may still be physically
        # held: injected keys would then become Ctrl+Alt+<char> shortcuts.
        self._release_modifiers()
        how = "paste"
        if (self.method == "paste" and len(out) <= LONG_TEXT_CHARS
                and self._clipboard is not None and self._clipboard.available):
            if not self._paste(out):
                how = "type (paste failed)"
                self._type(out)
        else:
            how = "type"
            self._type(out)
        log.info("injected %d chars via %s into window %s", len(out), how, _foreground_window())
        self._last_text = out
        self._last_time = time.monotonic()

    def _focus_moved(self) -> bool:
        """True if another window took the focus since the live text started (Windows)."""
        now = _foreground_window()
        return self._live_hwnd is not None and now is not None and now != self._live_hwnd

    def _reset_live(self) -> None:
        self._live_utterance = None
        self._live_text = ""
        self._live_prefix = ""
        self._live_hwnd = None

    def _update_partial(self, utterance_id: int, text: str) -> None:
        if self._abandoned == utterance_id:
            return                                    # focus moved: only the final will be typed
        if not self._ensure_backend():
            return
        if self._live_utterance != utterance_id:
            self._live_utterance = utterance_id
            self._live_hwnd = _foreground_window()
            spaced = smart_spacing(text, self._last_text, time.monotonic() - self._last_time)
            self._live_prefix = spaced[:-len(text)] if text and spaced.endswith(text) else ""
            self._live_text = ""
        elif self._focus_moved():
            # Backspacing/typing now would corrupt a *different* window: stop live typing for
            # this utterance and fall back to typing the final text only.
            log.info("focus moved during live typing; falling back to the final text only")
            self._abandoned = utterance_id
            self._reset_live()
            return
        desired = self._live_prefix + text
        if not self._replace_live_text(desired):
            self._reset_live()
            return
        self._live_text = desired

    def _finalize_partial(self, utterance_id: int, text: str) -> None:
        if self._abandoned == utterance_id:
            self._abandoned = None
            self._inject(text) if text.strip() else None
            return
        if self._live_utterance != utterance_id:
            if text.strip():
                self._inject(text)
            return
        if self._focus_moved():                       # moved right before the final landed
            self._reset_live()
            if text.strip():
                self._inject(text)
            return
        desired = self._live_prefix + text if text.strip() else ""
        if self._replace_live_text(desired):
            if desired:
                self._last_text = desired
                self._last_time = time.monotonic()
        self._reset_live()

    def _replace_live_text(self, desired: str) -> bool:
        """Replace only the changed suffix, keeping partial updates responsive."""
        if not self._ensure_backend():
            return False
        self._release_modifiers()
        common = 0
        limit = min(len(self._live_text), len(desired))
        while common < limit and self._live_text[common] == desired[common]:
            common += 1
        for _ in range(len(self._live_text) - common):
            self._ctl.press(self._kb.Key.backspace)
            self._ctl.release(self._kb.Key.backspace)
        suffix = desired[common:]
        if suffix:
            self._type(suffix)
        return True

    def _paste(self, text: str) -> bool:
        assert self._clipboard is not None
        previous = self._clipboard.get()
        if not self._clipboard.set(text):
            return False
        pasted = False
        try:
            time.sleep(CLIPBOARD_SETTLE_S)
            modifier = self._kb.Key.cmd if sys.platform == "darwin" else self._kb.Key.ctrl
            with self._ctl.pressed(modifier):
                self._ctl.press("v")
                self._ctl.release("v")
            pasted = True
            # The target app reads the clipboard asynchronously when it processes
            # the Ctrl+V message; restoring too early would paste the *old* content.
            time.sleep(PASTE_RESTORE_DELAY_S)
            return True
        finally:
            if not pasted:
                time.sleep(PASTE_RESTORE_DELAY_S)
            restored = self._clipboard.set(previous if previous is not None else "")
            if not restored:
                log.warning("could not restore or clear clipboard after paste")

    def _type(self, text: str) -> None:
        # Chunking with tiny pauses keeps slow apps (Electron, browsers) from
        # dropping or reordering characters under a burst of synthetic events.
        for i in range(0, len(text), TYPE_CHUNK_CHARS):
            self._ctl.type(text[i:i + TYPE_CHUNK_CHARS])
            time.sleep(TYPE_CHUNK_PAUSE_S)

    def _release_modifiers(self) -> None:
        Key = self._kb.Key
        names = ("ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r", "alt_gr",
                 "shift", "shift_l", "shift_r")
        if sys.platform == "win32":
            # Only release keys that are really down: a stray Alt key-up can
            # flash the menu bar in some apps.
            vk = {"ctrl": 0x11, "ctrl_l": 0xA2, "ctrl_r": 0xA3, "alt": 0x12, "alt_l": 0xA4,
                  "alt_r": 0xA5, "alt_gr": 0xA5, "shift": 0x10, "shift_l": 0xA0, "shift_r": 0xA1}
            try:
                user32, _ = _win()
                names = tuple(n for n in names if user32.GetAsyncKeyState(vk[n]) & 0x8000)
            except Exception:
                pass
        for name in names:
            key = getattr(Key, name, None)
            if key is None:
                continue
            try:
                self._ctl.release(key)
            except Exception:
                pass

    def _report(self, msg: str) -> None:
        if self._on_error is None:
            return
        try:
            self._on_error(msg)
        except Exception:
            log.exception("on_error callback raised")


# ---------------------------------------------------------------------- self-test
if __name__ == "__main__":
    assert smart_spacing("world", "Hello", 1.0) == " world"
    assert smart_spacing("world", "Hello ", 1.0) == "world"          # prev ends with space
    assert smart_spacing(" world", "Hello", 1.0) == " world"         # new starts with space
    assert smart_spacing(", world", "Hello", 1.0) == ", world"       # punctuation attaches
    assert smart_spacing("? sim", "Hello", 1.0) == "? sim"
    assert smart_spacing("world", "Hello", 31.0) == "world"          # idle reset
    assert smart_spacing("world", None, 1.0) == "world"              # first final
    assert smart_spacing("", "Hello", 1.0) == ""
    assert smart_spacing("Olá", "Hello.", 29.9) == " Olá"
    assert smart_spacing("x", "a\n", 1.0) == "x"                     # newline counts as whitespace
    print("typer spacing self-test OK")
