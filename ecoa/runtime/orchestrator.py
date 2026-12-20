"""Runtime coordinator for Ecoa's threaded dictation pipeline."""
from __future__ import annotations

import copy
import json
import logging
import queue
import threading
import time

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from ..application.contracts import AppState, AudioSegment, StatusEvent, TranscriptEvent
from ..application.ports import SettingsWriter
from ..application.process_transcript import ProcessTranscript
from ..application.settings import AppConfig
from ..domain import vocabulary
from ..domain.corrections import CorrectionMatch, RepetitionCorrectionSuggester
from ..domain.text_cleaner import TextCleaner
from ..infrastructure import gpu_setup
from ..infrastructure.ai_cleanup import AICleaner
from ..infrastructure.audio import (
    AudioStreamer,
    LoopbackStreamer,
    Segmenter,
    VoiceActivityDetector,
)
from ..infrastructure.hotkeys import HotkeyManager, format_combo
from ..infrastructure.paths import APP_DIR
from ..infrastructure.storage import HistoryStore
from ..infrastructure.speakers import SpeakerTracker
from ..infrastructure.transcriber import Transcriber
from ..infrastructure.typer import TextTyper
from ..infrastructure.windows.window_title import foreground_project_hint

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
    read_aloud = pyqtSignal()
    meeting_summary = pyqtSignal(object)
    correction_candidate = pyqtSignal(object)
    correction_applied = pyqtSignal(object)
    correction_undone = pyqtSignal(object)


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

    def __init__(self, cfg: AppConfig, *, config_writer: SettingsWriter, lazy: bool = False) -> None:
        self.cfg = cfg
        self.config_writer = config_writer
        self.lazy = lazy
        self.mode = cfg.ui.start_mode if cfg.ui.start_mode in MODES else "typing"
        self.bridge = QtBridge()

        # --- queues: bounded so a slow consumer applies back-pressure instead of
        #     growing memory forever. Policy for overflow lives in each producer.
        self.segment_q: queue.Queue[AudioSegment] = queue.Queue(maxsize=16)

        # --- components
        self.streamer = AudioStreamer(cfg.audio, on_level=self.bridge.level.emit,
                                      on_error=self._on_audio_error)
        self.loopback = LoopbackStreamer(cfg.audio, on_error=self._on_audio_error)
        self.vad = VoiceActivityDetector(cfg.audio)
        self.loopback_vad = VoiceActivityDetector(cfg.audio)
        self.segmenter = Segmenter(cfg.audio, self.streamer.frames, self.segment_q, self.vad)
        self.loopback_segmenter = Segmenter(
            cfg.audio,
            self.loopback.frames,
            self.segment_q,
            self.loopback_vad,
            source="loopback",
            id_start=1_000_000,
        )
        self.speaker_tracker = SpeakerTracker()
        self.vocab = vocabulary.parse_entries(cfg.text.vocabulary)
        self.correction_suggester = RepetitionCorrectionSuggester(
            enabled=cfg.text.correction_suggestions
        )
        self.transcriber = self._new_transcriber()
        self.cleaner = TextCleaner()
        self.cleaner.remove_fillers = bool(cfg.text.remove_fillers)
        self.transcript_processor = ProcessTranscript(self.cleaner, self.vocab)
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
        self._final_texts: list[tuple[int, str]] = []
        self._final_context_lock = threading.RLock()
        self._last_final_text: str | None = None # for "copy last"
        self._last_final_at = 0.0                # its created_at (history key)
        self._last_final_utterance_id: int | None = None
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
        self.loopback_segmenter.start()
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
        hk.on("read_aloud", self.bridge.read_aloud.emit)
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
        for fn in (self.hotkeys.stop, self.streamer.stop, self.loopback.stop,
                   self.segmenter.stop, self.loopback_segmenter.stop,
                   self.typer.stop, self.store.close):
            try:
                fn()
            except Exception:  # shutdown must always complete
                log.exception("error during shutdown (%s)", getattr(fn, "__qualname__", fn))

    def clear_history(self) -> None:
        """Clear persisted transcript history in response to the UI's Clear action."""
        self.store.clear_all()
        log.info("transcript history cleared")

    def summarize_meeting(self, transcript: str) -> None:
        """Summarize explicitly confirmed transcript text off the GUI thread."""
        text = (transcript or "").strip()
        if not text:
            return
        def work() -> None:
            result = self.ai.summarize(text)
            self.bridge.meeting_summary.emit(
                (result or "", "" if result else f"Resumo indisponível ({self.ai.last_error or 'erro inesperado'}).")
            )
        threading.Thread(target=work, name="meeting-summary", daemon=True).start()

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
            hint = foreground_project_hint()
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
            from ..infrastructure.transcriber import _register_cuda_dlls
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
            with self._final_context_lock:
                self.correction_suggester.reset()
            if self.cfg.ui.meeting_mode:
                self.speaker_tracker.reset()
                try:
                    self.loopback.start()
                except Exception as exc:
                    log.warning("could not start loopback capture: %s", exc)
                    self.bridge.toast.emit(f"Não foi possível iniciar o áudio da reunião: {exc}", "warn")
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
        self.loopback.stop()
        threading.Timer(0.15, self.segmenter.flush).start()
        if self.cfg.ui.meeting_mode:
            threading.Timer(0.15, self.loopback_segmenter.flush).start()
        self._touch()
        self._emit_status(AppState.READY, "Pronto", detail=self._hotkey_hint())

    def toggle_mode(self) -> None:
        with self._lock:
            self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        if self.mode == "typing":
            self.typer.reset_spacing()
        self.bridge.mode.emit(self.mode)
        self.bridge.toast.emit(f"Modo: {'DIGITAÇÃO' if self.mode == 'typing' else 'NA TELA'}", "info")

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
        utt = self.segmenter._utt_id          # the utterance this release closes (0 = none)
        if started:
            self.stop_listening()             # stop_listening flushes the utterance
        else:
            threading.Timer(0.15, self.segmenter.flush).start()
        # Restore the previous mode only after the final has been typed.
        threading.Timer(0.1, self._restore_mode_after_ptt, args=(utt,)).start()

    def _restore_mode_after_ptt(self, utt: int) -> None:
        # Wait until the flushed final was queued and processed (bounded wait) so it is
        # still treated as "typing". The segmenter stays in SPEECH until its final is queued;
        # an empty queue alone is not enough, the flush runs 0.15 s after release.
        deadline = time.monotonic() + 10
        seg = self.segmenter
        # Only the released utterance holds the mode: new speech after release is not typed.
        while (((seg.state == seg.SPEECH and seg._utt_id == utt) or not self.segment_q.empty()
                or self._busy) and time.monotonic() < deadline):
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
                                             "toggle_visibility", "read_aloud")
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
        meeting = bool(prefs.get("meeting_mode", c.ui.meeting_mode))
        meeting_changed = meeting != c.ui.meeting_mode
        extra_changed = self._apply_text_prefs(prefs)

        for k, v in new_hotkeys.items():
            setattr(c.hotkeys, k, v)
        c.model.model_size, c.model.language, c.model.idle_unload_min = model, lang, idle
        c.ui.native_backdrop = backdrop
        c.model.device = device
        c.audio.device = mic
        c.ui.meeting_mode = meeting
        if (new_hotkeys or model_changed or lang_changed or idle_changed or backdrop_changed
                or device_changed or mic_changed or meeting_changed or extra_changed):
            try:
                self.config_writer.save(c)    # persist so the next launch uses the choice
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
        if meeting_changed:
            if meeting and self._listening:
                self.speaker_tracker.reset()
                try:
                    self.loopback.start()
                except Exception as exc:
                    log.warning("could not start loopback capture: %s", exc)
            elif not meeting:
                self.loopback.stop()
                threading.Timer(0.15, self.loopback_segmenter.flush).start()
        if (model_changed or device_changed) and (self._ready.is_set() or self._loading):
            self._start_load(replace=self._ready.is_set())
        # (unloaded + lazy: the new size simply loads next time it is needed)

    def _apply_text_prefs(self, prefs: dict) -> bool:
        """Words / cleanup / microphone-silence prefs (no model reload). True if any changed."""
        t, a = self.cfg.text, self.cfg.audio
        changed = False
        for key, attr in (("writing_profile", "writing_profile"), ("active_template", "active_template")):
            if key in prefs and prefs[key] is not None and str(prefs[key]) != getattr(t, attr):
                setattr(t, attr, str(prefs[key]))
                changed = True
        if "personal_templates" in prefs and prefs["personal_templates"] is not None:
            templates = [{"name": str(item["name"]).strip()[:60],
                          "content": str(item["content"]).strip()[:2000]}
                         for item in prefs["personal_templates"] if isinstance(item, dict)
                         and str(item.get("name", "")).strip() and str(item.get("content", "")).strip()]
            if templates != t.personal_templates:
                t.personal_templates = templates
                changed = True
        for key, obj, attr, conv in (("remove_fillers", t, "remove_fillers", bool),
                                     ("window_title_hint", t, "window_title_hint", bool),
                                     ("ai_cleanup", t, "ai_cleanup", bool),
                                     ("correction_suggestions", t, "correction_suggestions", bool),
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
        self.transcript_processor = ProcessTranscript(self.cleaner, self.vocab)
        self.transcriber.hint_terms = vocabulary.prompt_terms(self.vocab)
        with self._final_context_lock:
            self.correction_suggester.enabled = bool(t.correction_suggestions)
            if not self.correction_suggester.enabled:
                self.correction_suggester.reset()
        return changed

    @staticmethod
    def _replace_span(text: str, start: int, end: int, replacement: str) -> str:
        if start < 0 or end < start or end > len(text):
            return text
        return text[:start] + replacement + text[end:]

    def apply_correction(self, match: CorrectionMatch) -> bool:
        old_target = self._replace_span(
            match.previous_text, match.previous_span_start, match.previous_span_end,
            match.corrected_text,
        )
        residual = match.current_residual_text
        speaker_tag = f"{match.speaker}: "
        if residual.strip() and match.previous_text.startswith(speaker_tag) and not residual.startswith(speaker_tag):
            residual = speaker_tag + residual
        with self._final_context_lock:
            if not self.store.replace_texts((
                (match.previous_created_at, old_target),
                (match.current_created_at, residual),
            )):
                self.bridge.toast.emit("Não foi possível atualizar a correção", "error")
                return False
            self._set_context_text(match.previous_utterance_id, old_target)
            self._set_context_text(match.current_utterance_id, residual)
            self._last_final_text = residual or old_target
            self._last_final_at = (
                match.current_created_at if residual else match.previous_created_at
            )
            self._last_final_utterance_id = (
                match.current_utterance_id if residual else match.previous_utterance_id
            )
            self.correction_suggester.rebase(
                utterance_id=match.previous_utterance_id,
                created_at=match.previous_created_at,
                text=old_target,
                source=match.source,
                speaker=match.speaker,
                timestamp=match.timestamp,
            )
        self.bridge.correction_applied.emit(match)
        return True

    def undo_correction(self, match: CorrectionMatch) -> bool:
        with self._final_context_lock:
            if not self.store.replace_texts((
                (match.previous_created_at, match.previous_text),
                (match.current_created_at, match.current_text),
            )):
                self.bridge.toast.emit("Não foi possível desfazer a correção", "error")
                return False
            self._set_context_text(match.previous_utterance_id, match.previous_text)
            self._set_context_text(match.current_utterance_id, match.current_text)
            if self._last_final_utterance_id in (
                match.previous_utterance_id, match.current_utterance_id
            ):
                self._last_final_text = match.current_text
                self._last_final_at = match.current_created_at
                self._last_final_utterance_id = match.current_utterance_id
            if self.correction_suggester.latest_utterance_id == match.previous_utterance_id:
                self.correction_suggester.rebase(
                    utterance_id=match.current_utterance_id,
                    created_at=match.current_created_at,
                    text=match.current_text,
                    source=match.source,
                    speaker=match.speaker,
                    timestamp=match.timestamp,
                )
        self.bridge.correction_undone.emit(match)
        return True

    def _set_context_text(self, utterance_id: int, text: str) -> None:
        for i, (uid, _old) in enumerate(self._final_texts):
            if uid == utterance_id:
                self._final_texts[i] = (uid, text)
                self._last_final = " ".join(t for _, t in self._final_texts if t)[-1000:]
                return

    def _remember_final(self, utterance_id: int, text: str) -> None:
        with self._final_context_lock:
            self._final_texts.append((utterance_id, text))
            if len(self._final_texts) > 100:
                del self._final_texts[:-100]
            self._last_final = " ".join(t for _, t in self._final_texts if t)[-1000:]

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
            self.store.keep(self._last_final_at)
            self.bridge.toast.emit("Último trecho copiado", "info")

    # ================================================================ pipeline
    _busy = False
    _next_partial_at = 0.0       # monotonic time before which new partials are skipped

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
        self._busy = True        # set before the queue looks empty, so waiters never miss this segment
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
            if not seg.is_final and (not self._partials_enabled
                                     or time.monotonic() < self._next_partial_at):
                self._busy = False
                continue
            t0 = time.monotonic()
            try:
                self._process(seg)
            except Exception as exc:  # never let one bad segment kill the pipeline
                log.exception("inference failed")
                self.bridge.toast.emit(f"Erro na transcrição: {exc}", "error")
            finally:
                self._busy = False
                if not seg.is_final:
                    # Adaptive cadence: rest as long as the preview took, so previews use at
                    # most half the GPU/CPU and a final rarely waits behind one.
                    done = time.monotonic()
                    self._next_partial_at = done + (done - t0)

    def _process(self, seg: AudioSegment) -> None:
        if seg.is_final:
            self._emit_status(AppState.PROCESSING, "Transcrevendo")
        prompt = self._last_final[-200:] if seg.is_final else None
        self._refresh_hints()
        ev: TranscriptEvent = self.transcriber.transcribe(seg, prompt=prompt)
        ev.source = seg.source
        ev.speaker = "Você" if seg.source == "mic" else "Participante"
        ev.time_to_text_ms = (time.monotonic() - seg.emitted_at) * 1000.0
        self._adapt_to_load(ev)

        ev = self.transcript_processor.execute(
            ev,
            previous_text=self._last_final,
            is_final=seg.is_final,
            final_cleanup=self._ai_clean if seg.is_final and self.cfg.text.ai_cleanup else None,
        )
        if seg.is_final:
            back = AppState.LISTENING if self._listening else AppState.READY
            self._emit_status(back, "Ouvindo" if back == AppState.LISTENING else "Pronto")
        if not ev.text:
            if seg.is_final:      # clear the grey partial preview
                if self.mode == "typing":
                    self.typer.finalize_partial(seg.utterance_id, "")
                self.bridge.transcript.emit(ev)
            return

        if self.cfg.ui.meeting_mode:
            if seg.source == "loopback":
                if seg.is_final:
                    try:
                        speaker = self.speaker_tracker.label(seg.audio, seg.started_wall_at)
                    except Exception:
                        log.exception("speaker tracking failed")
                        speaker = "Participante"
                    ev.speaker = speaker or "Participante"
                else:
                    ev.speaker = "Participante"
            else:
                ev.speaker = "Você"
            ev.text = f"{ev.speaker}: {ev.text}"

        correction_match = None
        if seg.is_final and self.cfg.text.correction_suggestions and self.mode != "typing":
            with self._final_context_lock:
                correction_match = self.correction_suggester.observe(
                    ev.text,
                    utterance_id=ev.utterance_id,
                    created_at=ev.created_at,
                    source=seg.source,
                    speaker=ev.speaker,
                    timestamp=seg.started_at,
                )
        elif seg.is_final and self.mode == "typing":
            with self._final_context_lock:
                self.correction_suggester.reset()

        if seg.is_final:
            if self.mode == "typing" and not self.cfg.ui.meeting_mode:
                self.typer.finalize_partial(seg.utterance_id, ev.text)
        self.bridge.transcript.emit(ev)
        if not seg.is_final:
            return

        self._remember_final(ev.utterance_id, ev.text)
        self._last_final_text = ev.text
        self._last_final_at = ev.created_at
        self._last_final_utterance_id = ev.utterance_id
        self._touch()
        try:
            self.store.add(ev, self.mode, keep=bool(self.cfg.ui.meeting_mode))
        except Exception:
            log.exception("could not save history")
        if correction_match is not None:
            self.bridge.correction_candidate.emit(correction_match)
        log.info("final (%.0f ms ttt, rtf %.2f): %s", ev.time_to_text_ms, ev.rtf, ev.text)

    def _ai_clean(self, text: str, language: str | None) -> str:
        """Claude cleanup of a final (text only). Any failure keeps the raw text + quiet toast."""
        template = next((str(item.get("content", "")) for item in self.cfg.text.personal_templates
                         if item.get("name") == self.cfg.text.active_template), "")
        out = self.ai.clean(text, language, profile=self.cfg.text.writing_profile, template=template)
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


