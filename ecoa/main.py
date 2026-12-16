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
import json
import logging
import queue
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

from . import gpu_setup, vocabulary
from .ai_cleanup import AICleaner
from .audio import AudioStreamer, Segmenter, VoiceActivityDetector
from .config import APP_DIR, AppConfig
from .events import AppState, AudioSegment, StatusEvent, TranscriptEvent
from .gui import OverlayGUI
from .hotkeys import HotkeyManager, format_combo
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
    gpu_hint = pyqtSignal(str)           # "auto" | "cuda": friendly NVIDIA-acceleration card
    mode = pyqtSignal(str)
    toggle_visibility = pyqtSignal()


class Orchestrator:
    """Owns every component and the two pipeline threads (segmenter + inference).

    Model lifecycle (tray-first, lightweight):

    * ``lazy=True`` (``--background``): nothing is loaded at startup. The model loads on the
      first *show* of the window or the first *listen*, and is freed again after
      ``cfg.model.idle_unload_min`` idle minutes (0 = never).
    * Switching model never interrupts dictation: the new model loads in the background while
      the current one keeps working, and is swapped in atomically when ready. Loads are
      serialized; a newer request supersedes an older one (generation counter).
    * Language changes do not reload anything.
    """

    #: rough seconds a model needs to load, used only for the progress estimate on first use
    _DEFAULT_LOAD_S = {"tiny": 2.0, "base": 3.0, "small": 5.0, "medium": 12.0, "large-v3": 25.0,
                       "large-v3-turbo": 12.0}

    def __init__(self, cfg: AppConfig, *, lazy: bool = False) -> None:
        self.cfg = cfg
        self.lazy = lazy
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
        self.vocab = vocabulary.parse_entries(cfg.text.vocabulary)
        self.transcriber = self._new_transcriber()
        self.cleaner = TextCleaner()
        self.cleaner.remove_fillers = bool(cfg.text.remove_fillers)
        self.ai = AICleaner(cfg.text.ai_model, cfg.text.ai_timeout_s)
        self._ai_notice_at = 0.0
        self.typer = TextTyper(cfg.hotkeys.typing_method,
                               on_error=lambda m: self.bridge.toast.emit(m, "error"))
        self.store = HistoryStore(cfg.history_db)
        self.hotkeys = HotkeyManager(cfg.hotkeys)

        # --- runtime state (touched from several threads → guarded by a lock)
        self._lock = threading.RLock()
        self._ready = threading.Event()          # a model is loaded and usable
        self._stop = threading.Event()           # app shutting down
        self._model_reload_lock = threading.Lock()   # one load at a time
        self._model_generation = 0
        self._loading = False
        self._listen_after_load = False
        self._idle_timer: threading.Timer | None = None
        self._last_activity = time.monotonic()
        self._listening = False
        self._ptt_active = False
        self._last_final = ""                    # for overlap de-dup + prompt context
        self._last_final_text: str | None = None # for "copy last"
        self._partials_enabled = True            # disabled automatically under overload
        self._slow_streak = 0
        self._live_typing_utterances: set[int] = set()
        self._last_speech = time.monotonic()     # for "Parar após silêncio"
        self._project_hint: str | None = None

        self._infer_thread = threading.Thread(target=self._inference_loop,
                                              name="inference", daemon=True)

    # ================================================================ lifecycle
    def start(self) -> None:
        self.segmenter.start()        # idles on an empty frame queue until the mic opens
        self._infer_thread.start()
        threading.Thread(target=self._silence_watch, name="silence-watch", daemon=True).start()
        if self.lazy:
            log.info("lazy start: model stays unloaded until the window is shown or listening starts")
            self._emit_status(AppState.READY, "Em espera")
        else:
            self.ensure_model()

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
            self.bridge.toast.emit(f"Atalhos globais indisponíveis: {exc}", "warn")

    def shutdown(self) -> None:
        log.info("shutting down")
        self._stop.set()
        self._cancel_idle_timer()
        for fn in (self.hotkeys.stop, self.streamer.stop, self.segmenter.stop,
                   self.typer.stop, self.store.close):
            try:
                fn()
            except Exception:  # shutdown must always complete
                log.exception("error during shutdown (%s)", getattr(fn, "__qualname__", fn))

    # ================================================================ status helpers
    def _model_label(self) -> str:
        t = self.transcriber
        return t.label if t.loaded else ""

    def _emit_status(self, state: AppState, message: str = "", detail: str = "",
                     progress: float | None = None, switching_to: str = "") -> None:
        self.bridge.status.emit(StatusEvent(
            state, message, detail=detail, progress=progress, model_ready=self._ready.is_set(),
            model_name=self._model_label(), switching_to=switching_to))

    def _idle_state(self) -> AppState:
        return AppState.LISTENING if self._listening else AppState.READY

    def _new_transcriber(self) -> Transcriber:
        t = Transcriber(copy.deepcopy(self.cfg.model), on_status=self._on_transcriber_status)
        t.hint_terms = vocabulary.prompt_terms(self.vocab)
        return t

    def _refresh_hints(self) -> None:
        """Vocabulary phrases (+ the focused window's project name) as model hints."""
        extra: list[str] = []
        if self.cfg.text.window_title_hint:
            hint = vocabulary.foreground_project_hint()
            if hint:
                self._project_hint = hint
            if self._project_hint:
                extra.append(self._project_hint)
        self.transcriber.hint_terms = vocabulary.prompt_terms(self.vocab, extra)

    def _on_transcriber_status(self, ev: StatusEvent) -> None:
        """The orchestrator owns state reporting; only surface the CPU fallback."""
        msg = (ev.message or "") + " " + (ev.detail or "")
        if "falling back to CPU" in msg or "Running on CPU" in msg:
            if not gpu_setup.cuda_installed():
                # The optional CUDA DLLs were never downloaded: not a failure, an offer.
                self.bridge.gpu_hint.emit("cuda")
            else:
                self.bridge.toast.emit("A placa de vídeo falhou — usando o processador (CPU)", "warn")

    # ================================================================ model lifecycle
    def _load_stats(self) -> dict:
        try:
            return json.loads((APP_DIR / "load_times.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _record_load_time(self, key: str, seconds: float) -> None:
        stats = self._load_stats()
        stats[key] = round(seconds, 2)
        try:
            (APP_DIR / "load_times.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
        except OSError:
            pass

    def ensure_model(self, listen_after: bool = False) -> None:
        """Load the model if it is neither loaded nor loading (non-blocking)."""
        with self._lock:
            if listen_after:
                self._listen_after_load = True
            if self._ready.is_set() or self._loading:
                return
        self._start_load(replace=False)

    def _start_load(self, *, replace: bool) -> None:
        """Load ``cfg.model`` on a worker. ``replace``: a model is active and stays in use
        until the new one is ready."""
        with self._lock:
            self._model_generation += 1
            generation = self._model_generation
            self._loading = True
            candidate = self._new_transcriber()
            active = self._ready.is_set()
        threading.Thread(target=self._load_and_swap, args=(candidate, generation, active),
                         name="model-loader", daemon=True).start()

    def _load_and_swap(self, cand: Transcriber, generation: int, was_active: bool) -> None:
        with self._model_reload_lock:                 # serialize: never two big models at once
            if generation != self._model_generation:
                return                                # superseded while waiting
            size = cand.cfg.model_size
            stats = self._load_stats()
            expected = float(stats.get(size) or self._DEFAULT_LOAD_S.get(size, 8.0))
            done = threading.Event()
            t0 = time.perf_counter()
            download = {"frac": None}
            cand.progress_cb = lambda f: download.__setitem__("frac", f)

            def ticker() -> None:
                """Progress while loading: real download fraction, else an estimate from the
                last measured load time of this model."""
                while not done.wait(0.25):
                    if generation != self._model_generation:
                        return
                    frac = download["frac"]
                    if cand.downloading and frac is None:
                        frac = None             # first use: the hub gives no byte progress -> indeterminate
                    elif frac is None:
                        frac = min(0.95, (time.perf_counter() - t0) / max(expected, 0.5))
                    else:
                        frac = min(0.95, frac)
                    detail = "download" if cand.downloading else ""
                    if was_active:
                        self._emit_status(self._idle_state(), detail=detail, progress=frac, switching_to=size)
                    else:
                        self._emit_status(AppState.LOADING, f"Carregando modelo {size}…", detail=detail,
                                          progress=frac)

            if was_active:
                self._emit_status(self._idle_state(), progress=0.0, switching_to=size)
            else:
                self._emit_status(AppState.LOADING, f"Carregando modelo {size}…", progress=0.0)
            threading.Thread(target=ticker, name="model-progress", daemon=True).start()
            try:
                cand.load()
                if generation != self._model_generation:
                    cand.unload()
                    return
                cand.set_language(self.cfg.model.language)   # may have changed while loading
            except Exception as exc:
                done.set()
                if generation != self._model_generation:
                    return
                log.exception("model load failed")
                with self._lock:
                    self._loading = False
                    if was_active:                           # keep dictating with the old model
                        self.cfg.model.model_size = self.transcriber.cfg.model_size
                if was_active:
                    self._emit_status(self._idle_state())
                else:
                    self.bridge.status.emit(StatusEvent(AppState.ERROR, "Falha ao carregar o modelo", str(exc)))
                self.bridge.toast.emit(f"Falha ao carregar o modelo: {exc}", "error")
                return
            done.set()
            elapsed = time.perf_counter() - t0
            log.info("model_load model=%s device=%s compute=%s took=%.2fs (%s)", size, cand.device,
                     cand.compute_type, elapsed, "switch" if was_active else "initial")
            if download["frac"] is None:        # download time would skew the next estimate
                self._record_load_time(size, elapsed)
            with self._lock:
                old, self.transcriber = self.transcriber, cand
                self._loading = False
                self._ready.set()
            if old is not cand and old.loaded:
                threading.Thread(target=old.unload, name="model-unload", daemon=True).start()
            self._touch()
            self._emit_status(self._idle_state(), "Pronto", detail=self._hotkey_hint())
            self.bridge.toast.emit(f"Modelo {size} pronto" if was_active else
                                   f"Pronto para falar — {self._hotkey_hint()}", "info")
            # Warm-up is no longer part of the "model ready" barrier. It may
            # cost a few seconds on CPU, but it must not keep both dictation
            # modes stuck in Loading and it is safe to run after the swap.
            threading.Thread(target=cand.warmup, name="model-warmup", daemon=True).start()
            self._maybe_hint_gpu()
            if self._listen_after_load:
                self._listen_after_load = False
                self.start_listening()

    def reload_model(self) -> None:
        """Re-register CUDA DLLs (just downloaded) and reload the model on the best device."""
        try:
            from .transcriber import _register_cuda_dlls
            _register_cuda_dlls()
        except Exception:
            log.debug("could not re-register CUDA DLLs", exc_info=True)
        if self._ready.is_set() or self._loading:
            self._start_load(replace=self._ready.is_set())

    def _unload_model(self, reason: str) -> None:
        with self._lock:
            if self._listening or self._loading or not self._ready.is_set():
                return
            self._ready.clear()
            old = self.transcriber
        old.unload()
        log.info("model unloaded (%s)", reason)
        self._emit_status(AppState.READY, "Em espera")

    # ---- idle unload
    def _touch(self) -> None:
        """Record activity and (re)arm the idle-unload timer."""
        self._last_activity = time.monotonic()
        self._cancel_idle_timer()
        minutes = int(self.cfg.model.idle_unload_min or 0)
        if minutes > 0 and self._ready.is_set() and not self._stop.is_set():
            t = threading.Timer(minutes * 60.0, self._idle_check)
            t.daemon = True
            self._idle_timer = t
            t.start()

    def _cancel_idle_timer(self) -> None:
        t, self._idle_timer = self._idle_timer, None
        if t is not None:
            t.cancel()

    def _idle_check(self) -> None:
        minutes = int(self.cfg.model.idle_unload_min or 0)
        if minutes <= 0 or self._stop.is_set():
            return
        idle = time.monotonic() - self._last_activity
        if self._listening or self._busy or idle < minutes * 60.0 - 1:
            self._touch()                         # still in use: check again later
            return
        self._unload_model(f"{minutes} min sem uso")

    def on_visibility(self, visible: bool) -> None:
        """GUI thread: the window was shown/hidden. Showing it is a reason to have the model."""
        self._touch()
        if visible:
            self.ensure_model()

    def _maybe_hint_gpu(self) -> None:
        """device="auto" + NVIDIA GPU + no CUDA DLLs: ask the GUI for its dismissible info card.

        The GUI owns the "Não mostrar de novo" state (QSettings). An explicit device="cuda"
        is handled by :meth:`_on_transcriber_status` instead.
        """
        try:
            if ((self.cfg.model.device or "auto").lower() == "auto"
                    and self.transcriber.device == "cpu"
                    and not gpu_setup.cuda_installed() and gpu_setup.has_nvidia_gpu()):
                self.bridge.gpu_hint.emit("auto")
        except Exception:  # a hint must never disturb start-up
            log.debug("gpu hint skipped", exc_info=True)

    def _hotkey_hint(self) -> str:
        h = self.cfg.hotkeys
        return (f"segure {format_combo(h.push_to_talk)} para falar · "
                f"{format_combo(h.toggle_listen)} para ouvir")

    # ================================================================ controls
    def toggle_listen(self) -> None:
        with self._lock:
            if self._listening or self._listen_after_load:
                self.stop_listening()
            else:
                self.start_listening()

    def start_listening(self) -> bool:
        with self._lock:
            if self._listening:
                return True
            if not self._ready.is_set():
                # Lazy / unloaded / still loading: load, then start by itself.
                self._listen_after_load = True
                self.bridge.toast.emit("Carregando o modelo — começo a ouvir assim que terminar…", "info")
                self.ensure_model(listen_after=True)
                return False
            try:
                self.streamer.start()
            except Exception as exc:
                self._on_audio_error(f"Não foi possível abrir o microfone: {exc}")
                return False
            if not self.streamer.running:   # streamer reports failures via on_error
                return False
            self._listening = True
            self._last_speech = time.monotonic()
            self._project_hint = None
            self._touch()
            self._emit_status(AppState.LISTENING, "Ouvindo")
            return True

    def stop_listening(self) -> None:
        with self._lock:
            self._listen_after_load = False
            if not self._listening:
                if self._loading is False and self._ready.is_set():
                    self._emit_status(AppState.READY, "Pronto", detail=self._hotkey_hint())
                return
            self._listening = False
        # Let the last ~150 ms of buffered frames reach the segmenter, then close the
        # utterance as a final so nothing the user said is lost.
        self.streamer.stop()
        threading.Timer(0.15, self.segmenter.flush).start()
        self._touch()
        self._emit_status(AppState.READY, "Pronto", detail=self._hotkey_hint())

    def toggle_mode(self) -> None:
        with self._lock:
            self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        if self.mode == "typing":
            self.typer.reset_spacing()
        self.bridge.mode.emit(self.mode)
        self.bridge.toast.emit(f"Modo: {'DIGITAÇÃO' if self.mode == 'typing' else 'OVERLAY'}", "info")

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
        """Apply what Settings saved. Opacity/theme/accent are applied by the UI itself.

        * hotkeys are re-registered live (config.json is the single source of truth);
        * the idle-unload delay takes effect immediately;
        * a language change updates the running model without reloading it;
        * only a different *model size* loads a new model - in the background, with the
          current one kept active until the new one is ready.
        """
        c = self.cfg
        new_hotkeys = {k: prefs[k] for k in ("push_to_talk", "toggle_listen", "toggle_mode",
                                             "toggle_visibility")
                       if prefs.get(k) and prefs[k] != getattr(c.hotkeys, k)}
        model = prefs.get("model_size") or c.model.model_size
        lang = prefs.get("language", c.model.language) or None
        idle = int(prefs.get("idle_unload_min", c.model.idle_unload_min) or 0)
        model_changed = model != c.model.model_size
        lang_changed = lang != (c.model.language or None)
        idle_changed = idle != c.model.idle_unload_min
        backdrop = bool(prefs.get("native_backdrop", c.ui.native_backdrop))
        backdrop_changed = backdrop != c.ui.native_backdrop
        device = "cpu" if not prefs.get("use_gpu", c.model.device != "cpu") else (
            c.model.device if c.model.device in ("auto", "cuda") else "auto")
        device_changed = device != c.model.device
        mic = prefs.get("mic_device", c.audio.device) or None
        mic_changed = mic != (c.audio.device or None)
        extra_changed = self._apply_text_prefs(prefs)

        for k, v in new_hotkeys.items():
            setattr(c.hotkeys, k, v)
        c.model.model_size, c.model.language, c.model.idle_unload_min = model, lang, idle
        c.ui.native_backdrop = backdrop
        c.model.device = device
        c.audio.device = mic
        if (new_hotkeys or model_changed or lang_changed or idle_changed or backdrop_changed
                or device_changed or mic_changed or extra_changed):
            try:
                c.save()                      # persist so the next launch uses the choice
            except OSError:
                log.exception("could not save config")
        if new_hotkeys:
            try:
                self.hotkeys.reload()
                self.bridge.toast.emit("Atalhos atualizados", "success")
            except Exception as exc:
                log.exception("could not re-register global hotkeys")
                self.bridge.toast.emit(f"Não foi possível atualizar os atalhos: {exc}", "error")
        if lang_changed:
            self.transcriber.set_language(lang)
        if idle_changed:
            self._touch()
        if mic_changed and self._listening:          # reopen the stream on the new device
            self.streamer.stop()
            try:
                self.streamer.start()
            except Exception as exc:
                self._on_audio_error(f"Não foi possível abrir o microfone: {exc}")
        if (model_changed or device_changed) and (self._ready.is_set() or self._loading):
            self._start_load(replace=self._ready.is_set())
        # (unloaded + lazy: the new size simply loads next time it is needed)

    def _apply_text_prefs(self, prefs: dict) -> bool:
        """Words / cleanup / microphone-silence prefs (no model reload). True if any changed."""
        t, a = self.cfg.text, self.cfg.audio
        changed = False
        for key, obj, attr, conv in (("remove_fillers", t, "remove_fillers", bool),
                                     ("window_title_hint", t, "window_title_hint", bool),
                                     ("ai_cleanup", t, "ai_cleanup", bool),
                                     ("auto_stop_silence_s", a, "auto_stop_silence_s", int)):
            if key in prefs and prefs[key] is not None and conv(prefs[key]) != getattr(obj, attr):
                setattr(obj, attr, conv(prefs[key]))
                changed = True
        if "vocabulary" in prefs and prefs["vocabulary"] is not None:
            vocab = [{"phrase": e.phrase, "heard_as": ", ".join(e.heard_as)}
                     for e in vocabulary.parse_entries(prefs["vocabulary"])]
            if vocab != t.vocabulary:
                t.vocabulary = vocab
                changed = True
        self.cleaner.remove_fillers = t.remove_fillers
        self.vocab = vocabulary.parse_entries(t.vocabulary)
        self.transcriber.hint_terms = vocabulary.prompt_terms(self.vocab)
        return changed

    # ---- "Parar após silêncio"
    def _silence_watch(self) -> None:
        while not self._stop.wait(0.5):
            limit = int(self.cfg.audio.auto_stop_silence_s or 0)
            if limit <= 0 or not self._listening or self._ptt_active:
                continue
            if self._busy or not self.segment_q.empty():
                self._last_speech = max(self._last_speech, time.monotonic() - limit / 2)
                continue
            if time.monotonic() - self._last_speech >= limit:
                log.info("auto-stop: %d s without speech", limit)
                self.stop_listening()
                self.bridge.toast.emit(f"Parei de ouvir após {limit} s de silêncio", "info")

    def copy_last(self) -> None:
        if self._last_final_text:
            QApplication.clipboard().setText(self._last_final_text)
            self.bridge.toast.emit("Último trecho copiado", "info")

    # ================================================================ pipeline
    _busy = False

    def _next_segment(self) -> AudioSegment | None:
        """Pop the next segment, skipping stale partials.

        Partials are *previews*: if newer audio is already waiting we skip the
        old one instead of spending ~hundreds of ms on text that is about to be
        replaced. Finals are never skipped.
        """
        try:
            seg = self.segment_q.get(timeout=0.5)
        except queue.Empty:
            return None
        self._last_speech = time.monotonic()       # the segmenter only emits voiced audio
        while not seg.is_final and not self.segment_q.empty():
            try:
                seg = self.segment_q.get_nowait()
            except queue.Empty:
                break
        return seg

    def _inference_loop(self) -> None:
        while not self._stop.is_set():
            # Do not pop a final (or partial) before a model is ready. Otherwise
            # the segment is lost while the loader/download is still running.
            if not self._ready.wait(timeout=0.1):
                continue
            seg = self._next_segment()
            if seg is None:
                continue
            if not seg.is_final and not self._partials_enabled:
                continue
            self._busy = True
            try:
                self._process(seg)
            except Exception as exc:  # never let one bad segment kill the pipeline
                log.exception("inference failed")
                self.bridge.toast.emit(f"Erro na transcrição: {exc}", "error")
            finally:
                self._busy = False

    def _process(self, seg: AudioSegment) -> None:
        if seg.is_final:
            self._emit_status(AppState.PROCESSING, "Transcrevendo")
        prompt = self._last_final[-200:] if seg.is_final else None
        self._refresh_hints()
        ev: TranscriptEvent = self.transcriber.transcribe(seg, prompt=prompt)
        ev.time_to_text_ms = (time.monotonic() - seg.emitted_at) * 1000.0
        self._adapt_to_load(ev)

        self.cleaner.language = ev.language
        ev.text = self.cleaner.clean(ev.text, previous=self._last_final if seg.is_final else "",
                                     is_final=seg.is_final)
        if ev.text and self.vocab:
            ev.text = vocabulary.apply_corrections(ev.text, self.vocab)
        if seg.is_final and ev.text and self.cfg.text.ai_cleanup:
            ev.text = self._ai_clean(ev.text, ev.language)
        if seg.is_final:
            back = AppState.LISTENING if self._listening else AppState.READY
            self._emit_status(back, "Ouvindo" if back == AppState.LISTENING else "Pronto")
        if not ev.text:
            if seg.is_final:      # clear the grey partial preview
                if self.mode == "typing":
                    self.typer.finalize_partial(seg.utterance_id, "")
                self.bridge.transcript.emit(ev)
            return

        if seg.is_final:
            if self.mode == "typing":
                self.typer.finalize_partial(seg.utterance_id, ev.text)
        self.bridge.transcript.emit(ev)
        if not seg.is_final:
            return

        self._last_final = (self._last_final + " " + ev.text).strip()[-1000:]
        self._last_final_text = ev.text
        self._touch()
        try:
            self.store.add(ev, self.mode)
        except Exception:
            log.exception("could not save history")
        log.info("final (%.0f ms ttt, rtf %.2f): %s", ev.time_to_text_ms, ev.rtf, ev.text)

    def _ai_clean(self, text: str, language: str | None) -> str:
        """Claude cleanup of a final (text only). Any failure keeps the raw text + quiet toast."""
        out = self.ai.clean(text, language)
        if out is None:
            now = time.monotonic()
            if now - self._ai_notice_at > 60:          # one notice per minute at most
                self._ai_notice_at = now
                self.bridge.toast.emit(f"Limpeza com IA indisponível ({self.ai.last_error}) — "
                                       "texto original inserido", "info")
            return text
        return out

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
            self.bridge.toast.emit("Sistema ocupado — prévia ao vivo pausada; o texto final não é afetado",
                                   "warn")
        elif not self._partials_enabled and self._slow_streak == 0:
            self._partials_enabled = True
            self.bridge.toast.emit("Prévia ao vivo retomada", "info")

    # ================================================================ errors
    def _on_audio_error(self, message: str) -> None:
        log.error("audio: %s", message)
        self.bridge.status.emit(StatusEvent(AppState.ERROR, "Problema no microfone", message))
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


def _release_single_instance_mutex() -> None:
    """Drop the mutex early (in-app update): the installer waits for it before replacing files."""
    global _mutex_handle
    if sys.platform != "win32" or not _mutex_handle:
        return
    import ctypes
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(_mutex_handle))
    _mutex_handle = None


def _quit_for_update(app: QApplication) -> None:
    """The verified installer is running: let it replace our files, it reopens Ecoa when done."""
    _release_single_instance_mutex()
    app.quit()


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


# ==================================================================== settings migration
def _migrate_qsettings_hotkeys(cfg: AppConfig) -> None:
    """Hotkeys used to be mirrored in QSettings (premium UI). config.json is the single source
    of truth now: adopt a customised QSettings value once, then drop the stale keys."""
    try:
        from PyQt6.QtCore import QSettings
        from .config import HotkeyConfig
        from .ui.windows import SETTINGS_APP, SETTINGS_ORG

        s = QSettings(SETTINGS_ORG, SETTINGS_APP)
        defaults, changed = HotkeyConfig(), False
        for key in ("push_to_talk", "toggle_listen", "toggle_visibility"):
            qk = f"settings/{key}"
            if not s.contains(qk):
                continue
            val, cur = str(s.value(qk) or ""), getattr(cfg.hotkeys, key)
            old_default = key == "toggle_visibility" and val == "<ctrl>+<alt>+h"
            if val and not old_default and val != cur and cur == getattr(defaults, key):
                setattr(cfg.hotkeys, key, val)
                changed = True
            s.remove(qk)
        if changed:
            cfg.save()
            log.info("migrated hotkeys from QSettings to config.json")
    except Exception:
        log.debug("hotkey migration skipped", exc_info=True)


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
    p.add_argument("--model", help="speech model id (see ecoa.model_catalog), e.g. small, large-v3-turbo, parakeet-tdt-0.6b-v3")
    p.add_argument("--language", help="force language, e.g. pt or en (default: auto)")
    p.add_argument("--device", choices=["auto", "cpu", "cuda"])
    p.add_argument("--compute-type", help="int8 | int8_float16 | float16 | float32")
    p.add_argument("--mic", help="input device index or name substring")
    p.add_argument("--mode", choices=MODES)
    p.add_argument("--ui", choices=["premium", "classic"], default="premium",
                   help="premium = glass Focus/Docked UI (default); classic = simple overlay card")
    p.add_argument("--background", "--minimized", dest="background", action="store_true",
                   help="start hidden in the system tray (no window, no model loaded until needed)")
    p.add_argument("--setup-gpu", action="store_true",
                   help="download the NVIDIA CUDA libraries (cuBLAS/cuDNN) for GPU acceleration and exit")
    p.add_argument("--dry-run", action="store_true",
                   help="with --setup-gpu: estimate selected DLL downloads without downloading them")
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
                msg = (f"{w.name} {w.version}  {w.selected_size / 1e6:.0f} MB selected / "
                       f"{w.size / 1e6:.0f} MB wheel  sha256={w.sha256}  {w.url}")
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

    _migrate_qsettings_hotkeys(cfg)
    orch = Orchestrator(cfg, lazy=args.background)
    if args.ui == "premium":
        from .ui import PremiumUI            # lazy: classic mode never loads the glass UI
        gui = PremiumUI(cfg.ui, hotkeys=cfg.hotkeys, model=cfg.model, app_cfg=cfg)
        gui.requestSettings.connect(orch.apply_settings)
        gui.requestGpuReload.connect(orch.reload_model)
        gui.visibilityChanged.connect(orch.on_visibility)
        gui.requestQuitForUpdate.connect(lambda: _quit_for_update(app))
    else:
        gui = OverlayGUI(cfg.ui)
    b = orch.bridge
    queued = Qt.ConnectionType.QueuedConnection   # explicit: always hop to the GUI thread
    b.transcript.connect(gui.on_transcript, queued)
    b.level.connect(gui.on_level, queued)
    b.status.connect(gui.on_state, queued)
    b.mode.connect(gui.set_mode, queued)
    b.toast.connect(lambda m, lvl: gui.toast(m, lvl), queued)
    if hasattr(gui, "show_gpu_hint"):
        b.gpu_hint.connect(gui.show_gpu_hint, queued)
    b.toggle_visibility.connect(lambda: gui.setVisible(not gui.isVisible()), queued)

    gui.requestToggleListen.connect(orch.toggle_listen)
    gui.requestToggleMode.connect(orch.toggle_mode)
    gui.requestCopyLast.connect(orch.copy_last)
    gui.requestQuit.connect(app.quit)
    app.aboutToQuit.connect(orch.shutdown)

    single_instance_server = _listen_for_second_launch(gui)   # noqa: F841 (must stay referenced)
    gui.set_mode(orch.mode)
    gui.on_state(StatusEvent(AppState.READY if args.background else AppState.LOADING,
                             "Em espera" if args.background else f"Carregando modelo {cfg.model.model_size}…",
                             model_ready=not args.background))
    if args.background and getattr(gui, "tray", None) is not None:
        log.info("started with --background: tray only, no window")
    else:
        gui.show()                                # no tray to come back from: never start invisible
    orch.start()
    start_update_check = getattr(gui, "start_update_check_soon", None)
    if start_update_check is not None:
        start_update_check()                      # background, after a delay; never blocks startup
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
