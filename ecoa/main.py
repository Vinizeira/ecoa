"""
Ecoa orchestrator — wires every pipeline stage together.

Thread map (see INTERFACES.md):

    PortAudio callback ──frames──▶ audio_q ──▶ Segmenter thread (VAD)
                                                   │ AudioSegment (partial / final)
                                                   ▼
                                               segment_q ──▶ Inference thread
                                                                │ Transcriber → TextCleaner
                                     ┌──────────────────────────┼─────────────────────┐
                                     ▼                          ▼                     ▼
                           QtBridge signal (GUI thread)   TextTyper thread      HistoryStore
                              OverlayGUI                  (typing mode,         (SQLite, finals)
                                                           finals only)
    pynput listener thread ──▶ HotkeyManager ──▶ QtBridge signals / Orchestrator methods

Rule of thumb: nothing slow ever runs on the GUI thread, and nothing touches a
widget outside the GUI thread — every cross-thread hop is a queue or a Qt signal.
"""
from __future__ import annotations

import argparse
import copy
import logging
import queue
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

from . import gpu_setup
from .audio import AudioStreamer, Segmenter, VoiceActivityDetector
from .config import APP_DIR, AppConfig
from .events import AppState, AudioSegment, StatusEvent, TranscriptEvent
from .gui import OverlayGUI
from .hotkeys import HotkeyManager
from .postprocess import TextCleaner
from .storage import HistoryStore
from .transcriber import Transcriber
from .typer import TextTyper

log = logging.getLogger("ecoa")

MODES = ("overlay", "typing")


class QtBridge(QObject):
    """Thread-safe fan-in to the GUI thread.

    Signals emitted from worker threads are delivered through Qt's event loop
    (AutoConnection resolves to QueuedConnection across threads), so slots on
    the OverlayGUI always run on the GUI thread.
    """

    transcript = pyqtSignal(object)      # TranscriptEvent
    level = pyqtSignal(float)            # mic RMS 0..1
    status = pyqtSignal(object)          # StatusEvent
    toast = pyqtSignal(str, str)         # message, level
    mode = pyqtSignal(str)
    toggle_visibility = pyqtSignal()


class Orchestrator:
    """Owns every component and the two pipeline threads (segmenter + inference)."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.mode = cfg.ui.start_mode if cfg.ui.start_mode in MODES else "overlay"
        self.bridge = QtBridge()

        # --- queues: bounded so a slow consumer applies back-pressure instead of
        #     growing memory forever. Policy for overflow lives in each producer.
        self.segment_q: queue.Queue[AudioSegment] = queue.Queue(maxsize=16)

        # --- components
        self.streamer = AudioStreamer(cfg.audio, on_level=self.bridge.level.emit,
                                      on_error=self._on_audio_error)
        self.vad = VoiceActivityDetector(cfg.audio)
        self.segmenter = Segmenter(cfg.audio, self.streamer.frames, self.segment_q, self.vad)
        self.transcriber = Transcriber(cfg.model, on_status=self.bridge.status.emit)
        self.cleaner = TextCleaner()
        self.typer = TextTyper(cfg.hotkeys.typing_method,
                               on_error=lambda m: self.bridge.toast.emit(m, "error"))
        self.store = HistoryStore(cfg.history_db)
        self.hotkeys = HotkeyManager(cfg.hotkeys)

        # --- runtime state (touched from several threads → guarded by a lock)
        self._lock = threading.RLock()
        self._ready = threading.Event()          # model loaded
        self._stop = threading.Event()           # app shutting down
        self._model_reload_lock = threading.Lock()
        self._model_generation = 0
        self._listening = False
        self._ptt_active = False
        self._last_final = ""                    # for overlap de-dup + prompt context
        self._last_final_text: str | None = None # for "copy last"
        self._partials_enabled = True            # disabled automatically under overload
        self._slow_streak = 0
        self._live_typing_utterances: set[int] = set()

        self._infer_thread = threading.Thread(target=self._inference_loop,
                                              name="inference", daemon=True)

    # ================================================================ lifecycle
    def start(self) -> None:
        self.segmenter.start()        # idles on an empty frame queue until the mic opens
        self._infer_thread.start()
        initial_transcriber = self.transcriber
        initial_generation = self._model_generation
        threading.Thread(
            target=lambda: self._load_model(
                transcriber=initial_transcriber, generation=initial_generation),
            name="model-loader", daemon=True,
        ).start()

        hk = self.hotkeys
        hk.on("toggle_listen", self.toggle_listen)
        hk.on("toggle_mode", self.toggle_mode)
        hk.on("toggle_visibility", self.bridge.toggle_visibility.emit)
        hk.on("ptt_press", self._on_ptt_press)
        hk.on("ptt_release", self._on_ptt_release)
        try:
            hk.start()
        except Exception as exc:  # e.g. pynput missing, Wayland without permissions
            log.warning("global hotkeys unavailable: %s", exc)
            self.bridge.toast.emit(f"Global hotkeys unavailable: {exc}", "warn")

    def shutdown(self) -> None:
        log.info("shutting down")
        self._stop.set()
        for fn in (self.hotkeys.stop, self.streamer.stop, self.segmenter.stop,
                   self.typer.stop, self.store.close):
            try:
                fn()
            except Exception:  # shutdown must always complete
                log.exception("error during shutdown (%s)", getattr(fn, "__qualname__", fn))

    def _load_model(self, *, transcriber: Transcriber | None = None,
                    warmup: bool = True, generation: int | None = None) -> None:
        """Runs on a background thread so the overlay is interactive immediately."""
        target = transcriber or self.transcriber
        # Serialize initial load and settings reloads. Rapid setting changes can
        # otherwise construct several large models at once and compete for disk,
        # CPU, GPU memory, and the inference lock.
        with self._model_reload_lock:
            if generation is not None and generation != self._model_generation:
                return
            try:
                target.load()
                if generation is not None and generation != self._model_generation:
                    return
                # Warmup is useful at startup, but repeating a full inference on
                # every model switch makes the app appear stuck after weights load.
                if warmup:
                    target.warmup()
                self._ready.set()
                self.bridge.status.emit(StatusEvent(AppState.READY, "Ready",
                                                    detail=self._hotkey_hint()))
                self.bridge.toast.emit(f"Ready — {self._hotkey_hint()}", "info")
                self._maybe_hint_gpu()
            except Exception as exc:
                if generation is not None and generation != self._model_generation:
                    return
                log.exception("model load failed")
                self.bridge.status.emit(StatusEvent(AppState.ERROR, "Model failed to load", str(exc)))
                self.bridge.toast.emit(f"Model failed to load: {exc}", "error")

    def _maybe_hint_gpu(self) -> None:
        """One-time toast: NVIDIA GPU present, but running on CPU because CUDA libs are missing."""
        marker = APP_DIR / ".gpu_hint_shown"
        try:
            if (self.transcriber.device == "cpu" and not marker.exists()
                    and not gpu_setup.cuda_installed() and gpu_setup.has_nvidia_gpu()):
                self.bridge.toast.emit(
                    "Placa NVIDIA detectada — ative a aceleração em Configurações", "info")
                marker.write_text("1", encoding="utf-8")
        except Exception:  # a hint must never disturb start-up
            log.debug("gpu hint skipped", exc_info=True)

    def _hotkey_hint(self) -> str:
        h = self.cfg.hotkeys
        return f"hold {h.push_to_talk} to talk · {h.toggle_listen} to listen"

    # ================================================================ controls
    def toggle_listen(self) -> None:
        with self._lock:
            if self._listening:
                self.stop_listening()
            else:
                self.start_listening()

    def start_listening(self) -> bool:
        with self._lock:
            if self._listening:
                return True
            if not self._ready.is_set():
                self.bridge.toast.emit("Model still loading — one moment…", "warn")
                return False
            try:
                self.streamer.start()
            except Exception as exc:
                self._on_audio_error(f"Could not open microphone: {exc}")
                return False
            if not self.streamer.running:   # streamer reports failures via on_error
                return False
            self._listening = True
            self.bridge.status.emit(StatusEvent(AppState.LISTENING, "Listening"))
            return True

    def stop_listening(self) -> None:
        with self._lock:
            if not self._listening:
                return
            self._listening = False
        # Let the last ~150 ms of buffered frames reach the segmenter, then close the
        # utterance as a final so nothing the user said is lost.
        self.streamer.stop()
        threading.Timer(0.15, self.segmenter.flush).start()
        self.bridge.status.emit(StatusEvent(AppState.READY, "Ready", detail=self._hotkey_hint()))

    def toggle_mode(self) -> None:
        with self._lock:
            self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        self.bridge.mode.emit(self.mode)
        self.bridge.toast.emit(f"Mode: {self.mode.upper()}", "info")

    def _on_ptt_press(self) -> None:
        # Push-to-talk always types into the focused app (Wispr Flow behaviour).
        with self._lock:
            if self._ptt_active:
                return
            self._ptt_active = True
            self._ptt_prev_mode = self.mode
            self._ptt_started_listening = not self._listening
            if self.mode != "typing":
                self.mode = "typing"
                self.bridge.mode.emit(self.mode)
        if self._ptt_started_listening:
            self.start_listening()

    def _on_ptt_release(self) -> None:
        with self._lock:
            if not self._ptt_active:
                return
            self._ptt_active = False
            started = self._ptt_started_listening
        if started:
            self.stop_listening()             # stop_listening flushes the utterance
        else:
            threading.Timer(0.15, self.segmenter.flush).start()
        # Restore the previous mode only after the final has been typed.
        threading.Timer(0.1, self._restore_mode_after_ptt).start()

    def _restore_mode_after_ptt(self) -> None:
        # Wait until the inference queue drained (bounded wait) so the final
        # produced by the flush is still treated as "typing".
        deadline = time.monotonic() + 10
        while (not self.segment_q.empty() or self._busy) and time.monotonic() < deadline:
            time.sleep(0.05)
        with self._lock:
            prev = getattr(self, "_ptt_prev_mode", self.mode)
            if not self._ptt_active and self.mode != prev:
                self.mode = prev
                self.bridge.mode.emit(self.mode)

    def apply_settings(self, prefs: dict) -> None:
        """Apply model, language and hotkey preferences saved in Settings.

        Opacity/theme are applied by the UI itself; model and hotkeys land here.
        """
        model = prefs.get("model_size") or self.cfg.model.model_size
        lang = prefs.get("language", self.cfg.model.language)
        push_to_talk = prefs.get("push_to_talk", self.cfg.hotkeys.push_to_talk)
        toggle_listen = prefs.get("toggle_listen", self.cfg.hotkeys.toggle_listen)
        toggle_visibility = prefs.get("toggle_visibility", self.cfg.hotkeys.toggle_visibility)
        model_changed = model != self.cfg.model.model_size or lang != self.cfg.model.language
        hotkeys_changed = (push_to_talk != self.cfg.hotkeys.push_to_talk
                           or toggle_listen != self.cfg.hotkeys.toggle_listen
                           or toggle_visibility != self.cfg.hotkeys.toggle_visibility)
        if not model_changed and not hotkeys_changed:
            return
        self.cfg.model.model_size, self.cfg.model.language = model, lang
        self.cfg.hotkeys.push_to_talk = push_to_talk
        self.cfg.hotkeys.toggle_listen = toggle_listen
        self.cfg.hotkeys.toggle_visibility = toggle_visibility
        try:
            self.cfg.save()                  # persist so the next launch uses the choice
        except OSError:
            log.exception("could not save config")
        if hotkeys_changed:
            try:
                self.hotkeys.stop()
                self.hotkeys.start()
                self.bridge.toast.emit("Keyboard shortcuts updated", "success")
            except Exception as exc:
                log.exception("could not restart global hotkeys")
                self.bridge.toast.emit(f"Could not update keyboard shortcuts: {exc}", "error")
        if not model_changed:
            return
        was_listening = self._listening
        if was_listening:
            self.stop_listening()
        self._ready.clear()                  # inference loop waits while we swap models
        self.bridge.status.emit(StatusEvent(AppState.LOADING, f"Carregando modelo {model}…"))
        with self._lock:
            self._model_generation += 1
            generation = self._model_generation
        candidate = Transcriber(copy.deepcopy(self.cfg.model), on_status=self.bridge.status.emit)
        self.transcriber = candidate

        def _reload() -> None:
            self._load_model(transcriber=candidate, warmup=False, generation=generation)
            if (generation == self._model_generation and was_listening
                    and self._ready.is_set()):
                self.start_listening()

        threading.Thread(target=_reload, name="model-reloader", daemon=True).start()

    def copy_last(self) -> None:
        if self._last_final_text:
            QApplication.clipboard().setText(self._last_final_text)
            self.bridge.toast.emit("Copied last transcript", "info")

    # ================================================================ pipeline
    _busy = False

    def _next_segment(self) -> AudioSegment | None:
        """Pop the next segment, skipping stale partials.

        Partials are *previews*: if newer audio is already waiting we skip the
        old one instead of spending ~hundreds of ms on text that is about to be
        replaced. Finals are never skipped.
        """
        try:
            seg = self.segment_q.get(timeout=0.2)
        except queue.Empty:
            return None
        while not seg.is_final and not self.segment_q.empty():
            try:
                seg = self.segment_q.get_nowait()
            except queue.Empty:
                break
        return seg

    def _inference_loop(self) -> None:
        while not self._stop.is_set():
            seg = self._next_segment()
            if seg is None:
                continue
            if not self._ready.wait(timeout=0.1):
                continue
            if not seg.is_final and not self._partials_enabled:
                continue
            self._busy = True
            try:
                self._process(seg)
            except Exception as exc:  # never let one bad segment kill the pipeline
                log.exception("inference failed")
                self.bridge.toast.emit(f"Transcription error: {exc}", "error")
            finally:
                self._busy = False

    def _process(self, seg: AudioSegment) -> None:
        if seg.is_final:
            self.bridge.status.emit(StatusEvent(AppState.PROCESSING, "Transcribing"))
        prompt = self._last_final[-200:] if seg.is_final else None
        ev: TranscriptEvent = self.transcriber.transcribe(seg, prompt=prompt)
        ev.time_to_text_ms = (time.monotonic() - seg.emitted_at) * 1000.0
        self._adapt_to_load(ev)

        ev.text = self.cleaner.clean(ev.text, previous=self._last_final if seg.is_final else "",
                                     is_final=seg.is_final)
        if seg.is_final:
            back = AppState.LISTENING if self._listening else AppState.READY
            self.bridge.status.emit(StatusEvent(back, back.value.capitalize()))
        if not ev.text:
            if seg.is_final:      # clear the grey partial preview
                if seg.utterance_id in self._live_typing_utterances or self.mode == "typing":
                    self.typer.finalize_partial(seg.utterance_id, "")
                self._live_typing_utterances.discard(seg.utterance_id)
                self.bridge.transcript.emit(ev)
            return

        if seg.is_final:
            if seg.utterance_id in self._live_typing_utterances or self.mode == "typing":
                self.typer.finalize_partial(seg.utterance_id, ev.text)
            self._live_typing_utterances.discard(seg.utterance_id)
        elif self.mode == "typing":
            self._live_typing_utterances.add(seg.utterance_id)
            self.typer.update_partial(seg.utterance_id, ev.text)
        self.bridge.transcript.emit(ev)
        if not seg.is_final:
            return

        self._last_final = (self._last_final + " " + ev.text).strip()[-1000:]
        self._last_final_text = ev.text
        try:
            self.store.add(ev, self.mode)
        except Exception:
            log.exception("could not save history")
        log.info("final (%.0f ms ttt, rtf %.2f): %s", ev.time_to_text_ms, ev.rtf, ev.text)

    def _adapt_to_load(self, ev: TranscriptEvent) -> None:
        """Graceful degradation when the CPU/GPU can't keep up.

        RTF > 1 means inference is slower than real time: we first drop partial
        previews (they are pure UX sugar) so finals keep flowing; once the
        machine recovers we re-enable them.
        """
        if ev.rtf > 1.0:
            self._slow_streak += 1
        else:
            self._slow_streak = max(0, self._slow_streak - 1)
        if self._partials_enabled and self._slow_streak >= 3:
            self._partials_enabled = False
            self.bridge.toast.emit("System busy — live preview paused, final text unaffected",
                                   "warn")
        elif not self._partials_enabled and self._slow_streak == 0:
            self._partials_enabled = True
            self.bridge.toast.emit("Live preview resumed", "info")

    # ================================================================ errors
    def _on_audio_error(self, message: str) -> None:
        log.error("audio: %s", message)
        self.bridge.status.emit(StatusEvent(AppState.ERROR, "Microphone problem", message))
        self.bridge.toast.emit(message, "error")


# ==================================================================== single instance
SINGLE_INSTANCE_NAME = "EcoaSingleInstance"   # also the Inno Setup AppMutex
_mutex_handle = None                          # kept alive for the process lifetime


def _acquire_single_instance_mutex() -> bool:
    """Create the named mutex. False if another Ecoa already owns it (Windows only).

    The Inno Setup installer/uninstaller watches the same name (``AppMutex``) so it
    can ask the user to close Ecoa before touching its files.
    """
    global _mutex_handle
    if sys.platform != "win32":
        return True
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _mutex_handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_NAME)
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS


def _notify_running_instance() -> None:
    """Ask the already-running Ecoa to show its window (best effort)."""
    sock = QLocalSocket()
    sock.connectToServer(SINGLE_INSTANCE_NAME)
    if sock.waitForConnected(1500):
        sock.write(b"show")
        sock.waitForBytesWritten(1000)
        sock.disconnectFromServer()


def _listen_for_second_launch(gui) -> QLocalServer:
    """Show/raise ``gui`` whenever a second Ecoa is launched and hands over to us."""
    QLocalServer.removeServer(SINGLE_INSTANCE_NAME)   # stale pipe from a crashed run
    server = QLocalServer()
    server.listen(SINGLE_INSTANCE_NAME)

    def _on_connection() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.close()
        gui.setVisible(True)
        for method in ("raise_", "activateWindow"):
            getattr(gui, method, lambda: None)()

    server.newConnection.connect(_on_connection)
    return server


# ==================================================================== entry point
def _setup_logging(verbose: bool) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)-12s %(name)s: %(message)s")
    file_h = RotatingFileHandler(APP_DIR / "ecoa.log", maxBytes=2_000_000,
                                 backupCount=3, encoding="utf-8")
    file_h.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(file_h)
    if sys.stderr is not None:            # windowed (no-console) builds have no stderr
        con_h = logging.StreamHandler()
        con_h.setFormatter(fmt)
        root.addHandler(con_h)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="ecoa", description="Real-time local voice-to-text")
    p.add_argument("--model", help="tiny|base|small|medium|large-v3|distil-large-v3")
    p.add_argument("--language", help="force language, e.g. pt or en (default: auto)")
    p.add_argument("--device", choices=["auto", "cpu", "cuda"])
    p.add_argument("--compute-type", help="int8 | int8_float16 | float16 | float32")
    p.add_argument("--mic", help="input device index or name substring")
    p.add_argument("--mode", choices=MODES)
    p.add_argument("--ui", choices=["premium", "classic"], default="premium",
                   help="premium = glass Focus/Docked UI (default); classic = simple overlay card")
    p.add_argument("--setup-gpu", action="store_true",
                   help="download the NVIDIA CUDA libraries (cuBLAS/cuDNN) for GPU acceleration and exit")
    p.add_argument("--dry-run", action="store_true",
                   help="with --setup-gpu: only resolve the download URLs and sizes")
    p.add_argument("--list-devices", action="store_true", help="list microphones and exit")
    p.add_argument("--save-config", action="store_true", help="write effective config and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    _setup_logging(args.verbose)

    if args.list_devices:
        for d in AudioStreamer.list_devices():
            print(d)
        return 0

    if args.setup_gpu:                      # run by the installer; own process, own dialog
        if args.dry_run:
            for w in gpu_setup.download_cuda(dry_run=True):
                msg = f"{w.name} {w.version}  {w.size / 1e6:.0f} MB  sha256={w.sha256}  {w.url}"
                log.info("dry-run: %s", msg)
                print(msg)
            return 0
        return gpu_setup.run_gui()

    cfg = AppConfig.load()
    if args.model:
        cfg.model.model_size = args.model
    if args.language:
        cfg.model.language = args.language
    if args.device:
        cfg.model.device = args.device
    if args.compute_type:
        cfg.model.compute_type = args.compute_type
    if args.mic:
        cfg.audio.device = int(args.mic) if args.mic.isdigit() else args.mic
    if args.mode:
        cfg.ui.start_mode = args.mode
    if args.save_config:
        cfg.save()
        print(f"config written to {APP_DIR / 'config.json'}")
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("Ecoa")
    app.setQuitOnLastWindowClosed(False)          # lives in the tray when hidden

    if not _acquire_single_instance_mutex():      # a second launch just surfaces the first
        log.info("Ecoa is already running; activating the existing window")
        _notify_running_instance()
        return 0

    orch = Orchestrator(cfg)
    if args.ui == "premium":
        from .ui import PremiumUI            # lazy: classic mode never loads the glass UI
        gui = PremiumUI(cfg.ui, hotkeys=cfg.hotkeys)
        gui.requestSettings.connect(orch.apply_settings)
    else:
        gui = OverlayGUI(cfg.ui)
    b = orch.bridge
    queued = Qt.ConnectionType.QueuedConnection   # explicit: always hop to the GUI thread
    b.transcript.connect(gui.on_transcript, queued)
    b.level.connect(gui.on_level, queued)
    b.status.connect(gui.on_state, queued)
    b.mode.connect(gui.set_mode, queued)
    b.toast.connect(lambda m, lvl: gui.toast(m, lvl), queued)
    b.toggle_visibility.connect(lambda: gui.setVisible(not gui.isVisible()), queued)

    gui.requestToggleListen.connect(orch.toggle_listen)
    gui.requestToggleMode.connect(orch.toggle_mode)
    gui.requestCopyLast.connect(orch.copy_last)
    gui.requestQuit.connect(app.quit)
    app.aboutToQuit.connect(orch.shutdown)

    single_instance_server = _listen_for_second_launch(gui)   # noqa: F841 (must stay referenced)
    gui.set_mode(orch.mode)
    gui.on_state(StatusEvent(AppState.LOADING, f"Loading {cfg.model.model_size} model…"))
    gui.show()
    orch.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
