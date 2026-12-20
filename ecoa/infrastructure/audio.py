"""
Audio capture, voice-activity detection and utterance segmentation.

Pipeline position::

    [PortAudio callback] --frames--> audio_q --> [Segmenter thread] --AudioSegment--> segment_q

* :class:`AudioStreamer` owns the microphone (``sounddevice.InputStream``) and pushes
  fixed-size float32 mono frames into a bounded queue. It never blocks in the realtime
  callback and recovers from device loss with a watchdog thread.
* :class:`VoiceActivityDetector` classifies a single frame as speech / non-speech using
  WebRTC's VAD when available, or an adaptive energy detector otherwise.
* :class:`Segmenter` is a small state machine (SILENCE -> SPEECH -> SILENCE) that turns
  the frame stream into :class:`~ecoa.events.AudioSegment` objects: periodic
  *partials* (whole utterance so far) and exactly one *final* per utterance.

Third-party dependencies (``sounddevice``, ``webrtcvad``) are optional at import time so
that the module can be compiled and self-tested on machines without them.
"""
from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np

from ecoa.application.settings import AudioConfig
from ecoa.application.contracts import AudioSegment

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- optional deps
try:  # PortAudio bindings; missing on headless CI or when the wheel is unavailable.
    import sounddevice as sd  # type: ignore[import-not-found]
except Exception as _exc:  # noqa: BLE001 - OSError if PortAudio lib is missing, ImportError otherwise
    sd = None  # type: ignore[assignment]
    _SD_IMPORT_ERROR: Exception | None = _exc
else:
    _SD_IMPORT_ERROR = None

try:  # provided by the ``webrtcvad-wheels`` package
    import webrtcvad  # type: ignore[import-not-found]
except Exception:  # noqa: BLE001
    webrtcvad = None  # type: ignore[assignment]

try:  # optional Windows WASAPI loopback capture
    import soundcard as sc  # type: ignore[import-not-found]
except Exception as _exc:  # noqa: BLE001
    sc = None  # type: ignore[assignment]
    _SC_IMPORT_ERROR: Exception | None = _exc
else:
    _SC_IMPORT_ERROR = None


def frame_samples(cfg: AudioConfig) -> int:
    """Number of samples in one VAD frame (e.g. 16 kHz * 30 ms = 480)."""
    return int(cfg.sample_rate * cfg.frame_ms / 1000)


def _rms(frame: np.ndarray) -> float:
    """Root-mean-square amplitude of a float32 frame in [-1, 1]."""
    if frame.size == 0:
        return 0.0
    # float64 accumulation avoids precision loss on long frames; cost is negligible for 480 samples.
    return float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))


# =========================================================================== AudioStreamer
class AudioStreamer:
    """Microphone capture into a bounded frame queue.

    The PortAudio callback runs on a realtime thread owned by the audio driver, so it does
    the bare minimum: copy channel 0, enqueue it, and (rarely) report the level. Anything
    that may block or log heavily is deferred to the watchdog thread.
    """

    #: Delays between reopen attempts after a device failure (exponential backoff).
    BACKOFF_S: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)
    #: A running stream that has not delivered a callback for this long is considered dead.
    STALL_TIMEOUT_S: float = 2.0
    #: Minimum interval between ``on_level`` calls (~20 Hz is plenty for a UI meter).
    LEVEL_INTERVAL_S: float = 0.05

    def __init__(self, cfg: AudioConfig, on_level: Callable[[float], None] | None = None,
                 on_error: Callable[[str], None] | None = None) -> None:
        self.cfg = cfg
        self.on_level = on_level
        self.on_error = on_error
        self.blocksize = frame_samples(cfg)
        self.frames: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=max(1, cfg.max_queue_frames))
        self.dropped_frames: int = 0

        self._stream: Any = None
        self._stream_lock = threading.Lock()       # guards _stream open/close
        self._running = False
        self._stop_evt = threading.Event()
        self._watchdog: threading.Thread | None = None

        # Written by the callback thread, read by the watchdog (plain attribute writes are atomic
        # under the GIL, so no lock is needed for these single-writer values).
        self._last_cb = 0.0
        self._last_level = 0.0
        self._stream_failed = False
        self._overflows = 0
        self._overflows_logged = 0

    # ------------------------------------------------------------------ public API
    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Open the input stream and start the watchdog. Errors are reported via ``on_error``."""
        if self._running:
            return
        if sd is None:
            msg = "Audio backend unavailable (sounddevice/PortAudio not installed)."
            log.error("%s Import error: %s", msg, _SD_IMPORT_ERROR)
            self._report_error(msg)
            return
        self._stop_evt.clear()
        self._running = True
        if not self._open_stream(self.cfg.device):
            # Let the watchdog drive the retry/backoff loop instead of failing hard.
            self._stream_failed = True
        self._watchdog = threading.Thread(target=self._watchdog_loop, name="AudioWatchdog",
                                          daemon=True)
        self._watchdog.start()

    def stop(self) -> None:
        """Close the stream and stop the watchdog. Safe to call multiple times."""
        self._running = False
        self._stop_evt.set()
        self._close_stream()
        wd = self._watchdog
        if wd is not None and wd.is_alive() and wd is not threading.current_thread():
            wd.join(timeout=2.0)
        self._watchdog = None

    @staticmethod
    def list_devices() -> list[dict]:
        """Return input-capable devices as plain dicts (empty list if sounddevice is missing)."""
        if sd is None:
            return []
        try:
            devices = sd.query_devices()
            default_in = sd.default.device[0] if sd.default.device is not None else None
            hostapis = sd.query_hostapis()
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not enumerate audio devices: %s", exc)
            return []
        out: list[dict] = []
        for idx, dev in enumerate(devices):
            if int(dev.get("max_input_channels", 0)) <= 0:
                continue
            api_idx = dev.get("hostapi", -1)
            try:
                api_name = hostapis[api_idx]["name"]
            except (IndexError, KeyError, TypeError):
                api_name = ""
            out.append({
                "index": idx,
                "name": dev.get("name", f"Device {idx}"),
                "channels": int(dev.get("max_input_channels", 0)),
                "default_samplerate": float(dev.get("default_samplerate", 0.0)),
                "hostapi": api_name,
                "is_default": idx == default_in,
            })
        return out

    # ------------------------------------------------------------------ stream management
    def _open_stream(self, device: int | str | None) -> bool:
        """(Re)open the InputStream on ``device``; returns True on success."""
        assert sd is not None
        self._close_stream()
        try:
            stream = sd.InputStream(
                samplerate=self.cfg.sample_rate,
                channels=max(1, self.cfg.channels),
                dtype="float32",
                blocksize=self.blocksize,       # one callback == one VAD frame
                device=device,
                latency="low",
                callback=self._callback,
                finished_callback=self._on_finished,
            )
            stream.start()
        except Exception as exc:  # noqa: BLE001 - PortAudioError, ValueError (bad device) ...
            log.warning("Failed to open input stream (device=%r): %s", device, exc)
            return False
        with self._stream_lock:
            self._stream = stream
        # Give the new stream a full grace period before the stall detector can fire.
        self._last_cb = time.monotonic()
        self._stream_failed = False
        log.info("Audio input opened: device=%r, %d Hz, block=%d", device,
                 self.cfg.sample_rate, self.blocksize)
        return True

    def _close_stream(self) -> None:
        with self._stream_lock:
            stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            stream.stop()
        except Exception:  # noqa: BLE001 - a dead device often throws on stop; ignore
            pass
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass

    def _on_finished(self) -> None:
        """PortAudio calls this when the stream ends; unexpected while running == device lost."""
        if self._running and not self._stop_evt.is_set():
            self._stream_failed = True

    # ------------------------------------------------------------------ realtime callback
    def _callback(self, indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        """PortAudio realtime callback. Must never raise and must stay allocation-light."""
        try:
            now = time.monotonic()
            self._last_cb = now
            if status:
                # Logging here could block on handler I/O; just count and let the watchdog log.
                if getattr(status, "input_overflow", False):
                    self._overflows += 1
            frame = indata[:, 0].copy()     # copy: PortAudio reuses indata's buffer
            try:
                self.frames.put_nowait(frame)
            except queue.Full:
                # Back-pressure: drop the OLDEST frame so latency stays bounded and the most
                # recent audio (what the user is saying now) is kept.
                try:
                    self.frames.get_nowait()
                except queue.Empty:
                    pass
                self.dropped_frames += 1
                try:
                    self.frames.put_nowait(frame)
                except queue.Full:
                    self.dropped_frames += 1
            if self.on_level is not None and now - self._last_level >= self.LEVEL_INTERVAL_S:
                self._last_level = now
                self.on_level(min(1.0, _rms(frame)))
        except Exception:  # noqa: BLE001 - an exception here would kill the stream
            self._stream_failed = True

    # ------------------------------------------------------------------ watchdog
    def _watchdog_loop(self) -> None:
        """Detect stalls/errors, log callback status, and reopen with exponential backoff."""
        while not self._stop_evt.wait(0.25):
            try:
                if self._overflows != self._overflows_logged:
                    log.warning("Audio input overflow (%d total); dropped frames so far: %d",
                                self._overflows, self.dropped_frames)
                    self._overflows_logged = self._overflows
                stalled = time.monotonic() - self._last_cb > self.STALL_TIMEOUT_S
                if not (self._stream_failed or stalled):
                    continue
                reason = "stopped responding" if stalled and not self._stream_failed else "failed"
                log.error("Audio input %s; attempting to reopen", reason)
                self._report_error(f"Microphone {reason}. Trying to reconnect...")
                if not self._recover():
                    if not self._stop_evt.is_set():
                        self._report_error("Microphone unavailable. Check that an input device "
                                           "is connected and not used exclusively by another app.")
                        self._running = False
                        self._close_stream()
                    return
            except Exception:  # noqa: BLE001 - watchdog must never die silently
                log.exception("Audio watchdog error")

    def _recover(self) -> bool:
        """Try to reopen the stream; first on the configured device, then the default one."""
        self._close_stream()
        for attempt, delay in enumerate(self.BACKOFF_S, start=1):
            if self._stop_evt.wait(delay):
                return False
            # First attempt honours the user's device; later ones fall back to the system default
            # (handles unplugged USB mics / changed device indices).
            device = self.cfg.device if attempt == 1 else None
            log.info("Reopening audio input (attempt %d/%d, device=%r)", attempt,
                     len(self.BACKOFF_S), device)
            if self._open_stream(device):
                log.info("Audio input recovered")
                return True
        return False

    def _report_error(self, msg: str) -> None:
        if self.on_error is None:
            return
        try:
            self.on_error(msg)
        except Exception:  # noqa: BLE001
            log.exception("on_error callback raised")


# =========================================================================== LoopbackStreamer
class LoopbackStreamer:
    """WASAPI loopback capture via ``soundcard`` with bounded, never-blocking queues."""

    BACKOFF_S: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)

    def __init__(self, cfg: AudioConfig, on_error: Callable[[str], None] | None = None) -> None:
        self.cfg = cfg
        self.on_error = on_error
        self.frames: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=max(1, cfg.max_queue_frames))
        self.dropped_frames = 0
        self.running = False
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._recorder: Any = None
        self._speaker_name = ""

    def start(self) -> None:
        if sc is None:
            msg = "Captura de áudio do sistema indisponível (soundcard não instalado)."
            log.error("%s Import error: %s", msg, _SC_IMPORT_ERROR)
            self._report_error(msg)
            return
        if self.running:
            return
        self._stop_evt.clear()
        self.running = True
        self._thread = threading.Thread(target=self.run, name="LoopbackCapture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        self._stop_evt.set()
        self._close_recorder()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _close_recorder(self) -> None:
        recorder, self._recorder = self._recorder, None
        if recorder is not None:
            try:
                recorder.__exit__(None, None, None)
            except Exception:
                pass

    def _open_recorder(self) -> Any:
        assert sc is not None
        speaker = sc.default_speaker()
        name = getattr(speaker, "name", str(speaker))
        microphone = sc.get_microphone(name, include_loopback=True)
        recorder = microphone.recorder(
            samplerate=self.cfg.sample_rate,
            channels=1,
            blocksize=frame_samples(self.cfg),
        )
        recorder.__enter__()
        self._recorder = recorder
        self._speaker_name = name
        log.info("Loopback audio opened: default speaker=%r, %d Hz, block=%d",
                 name, self.cfg.sample_rate, frame_samples(self.cfg))
        return recorder

    def run(self) -> None:
        attempt = 0
        while not self._stop_evt.is_set():
            recorder = None
            try:
                recorder = self._open_recorder()
                attempt = 0
                while not self._stop_evt.is_set():
                    try:
                        speaker_name = getattr(sc.default_speaker(), "name", "")
                    except Exception:
                        speaker_name = self._speaker_name
                    if speaker_name and speaker_name != self._speaker_name:
                        log.info("Default speaker changed: %r -> %r", self._speaker_name, speaker_name)
                        break
                    data = recorder.record(numframes=frame_samples(self.cfg))
                    if data is None:
                        continue
                    arr = np.asarray(data, dtype=np.float32)
                    if arr.ndim == 2:
                        arr = arr[:, 0]
                    arr = arr.reshape(-1)
                    if arr.size == 0:
                        continue
                    if arr.size != frame_samples(self.cfg):
                        arr = arr[:frame_samples(self.cfg)]
                    try:
                        self.frames.put_nowait(arr.copy())
                    except queue.Full:
                        try:
                            self.frames.get_nowait()
                        except queue.Empty:
                            pass
                        self.dropped_frames += 1
                        try:
                            self.frames.put_nowait(arr.copy())
                        except queue.Full:
                            self.dropped_frames += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("Loopback capture failed: %s", exc)
                self._report_error(f"Não foi possível abrir o áudio do sistema: {exc}")
            finally:
                self._close_recorder()
            if self._stop_evt.is_set():
                break
            delay = self.BACKOFF_S[min(attempt, len(self.BACKOFF_S) - 1)]
            attempt += 1
            if self._stop_evt.wait(delay):
                break
        self.running = False

    def _report_error(self, msg: str) -> None:
        if self.on_error is not None:
            try:
                self.on_error(msg)
            except Exception:
                log.exception("loopback on_error callback raised")


# =========================================================================== VAD
class VoiceActivityDetector:
    """Per-frame speech classifier.

    ``backend == "webrtc"`` uses Google's WebRTC VAD (GMM on sub-band energies; robust and
    ~microseconds per frame). It needs 16-bit PCM frames of exactly 10/20/30 ms at
    8/16/32/48 kHz. Otherwise (or if ``webrtcvad`` is missing) an adaptive energy detector is
    used: a frame is speech when its RMS exceeds ``max(energy_threshold, 3 * noise_floor)``,
    where the noise floor is an exponential moving average of RMS measured during silence.
    """

    _NOISE_ALPHA = 0.05          # EMA weight of new silence frames (~20-frame / 0.6 s memory)
    _NOISE_RATIO = 3.0           # speech must be ~10 dB above the noise floor

    def __init__(self, cfg: AudioConfig) -> None:
        self.cfg = cfg
        self._vad: Any = None
        self._noise: float | None = None
        valid_webrtc = cfg.frame_ms in (10, 20, 30) and cfg.sample_rate in (8000, 16000, 32000, 48000)
        if cfg.vad_backend == "webrtc" and webrtcvad is not None and valid_webrtc:
            try:
                self._vad = webrtcvad.Vad(int(min(3, max(0, cfg.vad_aggressiveness))))
            except Exception as exc:  # noqa: BLE001
                log.warning("webrtcvad init failed (%s); using energy VAD", exc)
                self._vad = None
        elif cfg.vad_backend == "webrtc":
            log.info("webrtcvad unavailable or unsupported frame format; using energy VAD")
        self.backend: str = "webrtc" if self._vad is not None else "energy"
        self._expected = frame_samples(cfg)

    @property
    def noise_floor(self) -> float:
        return self._noise or 0.0

    def is_speech(self, frame: np.ndarray) -> bool:
        if self._vad is not None and len(frame) == self._expected:
            try:
                # float32 [-1, 1] -> little-endian int16 PCM bytes, as webrtcvad expects.
                pcm = (np.clip(frame, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                return bool(self._vad.is_speech(pcm, self.cfg.sample_rate))
            except Exception:  # noqa: BLE001 - malformed frame; fall through to energy
                pass
        return self._energy_is_speech(frame)

    def _energy_is_speech(self, frame: np.ndarray) -> bool:
        rms = _rms(frame)
        if self._noise is None:
            # Seed the floor from the first frame, but never assume speech-level noise.
            self._noise = min(rms, self.cfg.energy_threshold)
        speech = rms > max(self.cfg.energy_threshold, self._noise * self._NOISE_RATIO)
        if not speech:
            # Only adapt during silence, otherwise long utterances would raise the floor
            # until speech itself was classified as noise.
            self._noise += self._NOISE_ALPHA * (rms - self._noise)
        return speech


# =========================================================================== Segmenter
class Segmenter(threading.Thread):
    """Turns a stream of VAD frames into partial/final :class:`AudioSegment` objects.

    All timing is measured in *audio samples*, not wall-clock time, so behaviour is
    deterministic and unaffected by scheduling jitter (frames arrive in real time anyway).
    """

    SILENCE, SPEECH = "silence", "speech"
    _ONSET_WINDOW = 5            # look at the last N frames ...
    _ONSET_VOICED = 3            # ... and require this many voiced to enter SPEECH
    _KEEP_TRAILING_MS = 300      # trailing silence kept on finals (natural word endings)

    def __init__(self, cfg: AudioConfig, frames: queue.Queue, out: queue.Queue,
                 vad: VoiceActivityDetector, *, source: str = "mic",
                 id_start: int = 0) -> None:
        super().__init__(name=f"Segmenter-{source}", daemon=True)
        self.cfg = cfg
        self.frames = frames
        self.out = out
        self.vad = vad
        self.source = source
        self._next_id = id_start
        self.dropped_partials = 0

        fs = frame_samples(cfg)
        self._frame_s = cfg.frame_ms / 1000.0
        self._pre_roll: collections.deque[np.ndarray] = collections.deque(
            maxlen=max(1, round(cfg.pre_roll_ms / cfg.frame_ms)))
        self._history: collections.deque[bool] = collections.deque(maxlen=self._ONSET_WINDOW)
        self._silence_frames_to_end = max(1, round(cfg.silence_to_end_ms / cfg.frame_ms))
        self._min_speech_frames = max(1, round(cfg.min_speech_ms / cfg.frame_ms))
        self._max_samples = int(cfg.max_segment_s * cfg.sample_rate)
        self._partial_samples = max(fs, int(cfg.partial_interval_s * cfg.sample_rate))
        self._overlap_samples = int(cfg.overlap_s * cfg.sample_rate)
        self._keep_trailing_frames = round(self._KEEP_TRAILING_MS / cfg.frame_ms)

        self._stop_evt = threading.Event()
        self._flush_evt = threading.Event()
        self._reset_utterance()
        self.state = self.SILENCE

    # ------------------------------------------------------------------ public API
    def stop(self) -> None:
        """Ask the thread to exit (pending utterance is discarded; call flush() first to keep it)."""
        self._stop_evt.set()
        if self.is_alive() and self is not threading.current_thread():
            self.join(timeout=2.0)

    def flush(self) -> None:
        """Force-close the current utterance as a final (e.g. push-to-talk release).

        Thread-safe: the request is executed on the segmenter thread after it has drained the
        frames already queued, so the tail of the utterance is not lost.
        """
        self._flush_evt.set()

    # ------------------------------------------------------------------ thread body
    def run(self) -> None:
        log.debug("Segmenter started (VAD backend: %s)", self.vad.backend)
        while not self._stop_evt.is_set():
            try:
                try:
                    frame = self.frames.get(timeout=0.1)
                except queue.Empty:
                    frame = None
                if frame is not None:
                    self.process_frame(frame)
                if self._flush_evt.is_set():
                    self._flush_evt.clear()
                    self._drain_and_flush()
            except Exception:  # noqa: BLE001 - never let the pipeline thread die
                log.exception("Segmenter error; resetting state")
                self._to_silence()
        log.debug("Segmenter stopped")

    def _drain_and_flush(self) -> None:
        while True:
            try:
                frame = self.frames.get_nowait()
            except queue.Empty:
                break
            self.process_frame(frame)
        self.finalize()

    # ------------------------------------------------------------------ state machine
    def process_frame(self, frame: np.ndarray) -> None:
        """Feed one frame (normally called from :meth:`run`; public for tests/offline use)."""
        voiced = self.vad.is_speech(frame)
        if self.state == self.SILENCE:
            self._pre_roll.append(frame)
            self._history.append(voiced)
            # Onset hangover: a few voiced frames out of the last N filters clicks/pops.
            if sum(self._history) >= self._ONSET_VOICED:
                self._start_utterance(list(self._pre_roll), voiced_count=sum(self._history))
            return

        # --- SPEECH
        self._buf.append(frame)
        self._samples += len(frame)
        if voiced:
            self._voiced_frames += 1
            self._silence_run = 0
        else:
            self._silence_run += 1

        if self._silence_run >= self._silence_frames_to_end:
            self.finalize()
        elif self._samples >= self._max_samples:
            self._forced_cut()
        elif voiced and self._samples - self._last_partial_at >= self._partial_samples:
            # Voiced frames only: a pause adds no new words, and an idle model picks up the
            # final as soon as the pause ends the utterance.
            self._last_partial_at = self._samples
            if self._voiced_frames >= self._min_speech_frames:
                self._emit(is_final=False)

    def finalize(self) -> None:
        """Close the current utterance: emit a final (unless too short) and return to SILENCE."""
        if self.state == self.SPEECH:
            # Trim most of the trailing silence that triggered the end; keep a little so word
            # endings / decays are not clipped.
            excess = self._silence_run - self._keep_trailing_frames
            if excess > 0 and len(self._buf) > excess:
                del self._buf[-excess:]
            if self._voiced_frames >= self._min_speech_frames or self._partials_sent:
                # Once partials were shown we always close them with a final so the UI never
                # keeps a dangling partial line.
                self._emit(is_final=True)
            else:
                log.debug("Dropped short utterance (%d voiced frames)", self._voiced_frames)
        self._to_silence()

    def _forced_cut(self) -> None:
        """Hit max_segment_s: emit a final and continue in a new utterance with overlap audio."""
        self._emit(is_final=True)
        audio = np.concatenate(self._buf) if self._buf else np.zeros(0, np.float32)
        tail = audio[-self._overlap_samples:] if self._overlap_samples > 0 else audio[:0]
        overlap_frames = round(len(tail) / max(1, frame_samples(self.cfg)))
        # The carried audio was (mostly) speech; count it so the continuation isn't dropped
        # as a "blip" if the speaker stops shortly after the cut.
        self._start_utterance([tail.copy()] if len(tail) else [], voiced_count=overlap_frames)

    def _start_utterance(self, frames: list[np.ndarray], voiced_count: int) -> None:
        self._reset_utterance()
        self.state = self.SPEECH
        self._next_id += 1
        self._utt_id = self._next_id
        self._buf = frames
        self._samples = sum(len(f) for f in frames)
        self._voiced_frames = voiced_count
        # Speech actually began `samples` ago (pre-roll / overlap included).
        self._started_at = time.monotonic() - self._samples / self.cfg.sample_rate
        self._started_wall_at = time.time() - self._samples / self.cfg.sample_rate
        self._pre_roll.clear()
        self._history.clear()

    def _reset_utterance(self) -> None:
        self._buf: list[np.ndarray] = []
        self._samples = 0
        self._voiced_frames = 0
        self._silence_run = 0
        self._last_partial_at = 0
        self._partials_sent = False
        self._utt_id = 0
        self._started_at = time.monotonic()

    def _to_silence(self) -> None:
        self._reset_utterance()
        self.state = self.SILENCE
        self._history.clear()
        self._pre_roll.clear()

    # ------------------------------------------------------------------ output
    def _emit(self, is_final: bool) -> None:
        if not self._buf:
            return
        seg = AudioSegment(
            utterance_id=self._utt_id,
            audio=np.concatenate(self._buf).astype(np.float32, copy=False),
            is_final=is_final,
            sample_rate=self.cfg.sample_rate,
            started_at=self._started_at,
            source=self.source,
            started_wall_at=getattr(self, "_started_wall_at", time.time()),
        )
        if not is_final:
            self._partials_sent = True
        self._put(seg)

    def _put(self, seg: AudioSegment) -> None:
        """Enqueue with the back-pressure policy: drop partials, never finals."""
        try:
            self.out.put_nowait(seg)
            return
        except queue.Full:
            pass
        if not seg.is_final:
            # Prefer replacing stale partials (they are superseded by this newer one anyway).
            if self._purge_partials() == 0:
                self.dropped_partials += 1
                return
            try:
                self.out.put_nowait(seg)
            except queue.Full:
                self.dropped_partials += 1
            return
        # Final: evict pending partials, then wait (bounded slices) until there is room.
        self._purge_partials()
        while not self._stop_evt.is_set():
            try:
                self.out.put(seg, timeout=0.2)
                return
            except queue.Full:
                continue
        log.warning("Segmenter stopped while a final segment was pending (utterance %d)",
                    seg.utterance_id)

    def _purge_partials(self) -> int:
        """Remove queued partial segments from ``out``; returns how many were removed."""
        q = self.out
        with q.mutex:
            kept = [s for s in q.queue if getattr(s, "is_final", True)]
            removed = len(q.queue) - len(kept)
            if removed:
                q.queue.clear()
                q.queue.extend(kept)
                # Keep task_done()/join() accounting consistent for consumers that use it.
                q.unfinished_tasks = max(0, q.unfinished_tasks - removed)
                q.not_full.notify(removed)
        self.dropped_partials += removed
        return removed


# =========================================================================== self-test
def _self_test() -> None:
    """Synthetic end-to-end check of VAD + Segmenter (no audio hardware required)."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = AudioConfig(vad_backend="energy", silence_to_end_ms=500)
    sr, fs = cfg.sample_rate, frame_samples(cfg)
    rng = np.random.default_rng(0)

    def noise(sec: float) -> np.ndarray:
        return (rng.standard_normal(int(sec * sr)) * 0.001).astype(np.float32)

    def tone(sec: float) -> np.ndarray:
        t = np.arange(int(sec * sr)) / sr
        return (0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32) + noise(sec)

    burst_lengths = [2.5, 1.6, 3.2]
    parts = [noise(1.0)]
    for b in burst_lengths:
        parts += [tone(b), noise(1.5)]
    parts.append(tone(0.1))               # 100 ms blip -> below min_speech_ms, must be dropped
    parts.append(noise(1.5))
    signal = np.concatenate(parts)
    frames = [signal[i:i + fs] for i in range(0, len(signal) - fs + 1, fs)]

    # --- synchronous path (deterministic)
    out: queue.Queue = queue.Queue()
    seg = Segmenter(cfg, queue.Queue(), out, VoiceActivityDetector(cfg))
    assert seg.vad.backend == "energy"
    for f in frames:
        seg.process_frame(f)
    seg.finalize()
    emitted: list[AudioSegment] = []
    while not out.empty():
        emitted.append(out.get_nowait())

    by_utt: dict[int, list[AudioSegment]] = collections.OrderedDict()
    for s in emitted:
        by_utt.setdefault(s.utterance_id, []).append(s)
    assert len(by_utt) == len(burst_lengths), f"expected {len(burst_lengths)} utterances, got {len(by_utt)}"
    for (uid, segs), blen in zip(by_utt.items(), burst_lengths):
        finals = [s for s in segs if s.is_final]
        partials = [s for s in segs if not s.is_final]
        assert len(finals) == 1 and segs[-1].is_final, f"utt {uid}: need exactly one final, last"
        # Partials are timed on the utterance buffer, which also holds pre-roll (<=0.3 s), hence
        # the upper bound; they only fire on voiced frames, so none during the trailing silence.
        lo = int((blen - cfg.min_speech_ms / 1000) // cfg.partial_interval_s) - 1
        hi = int((blen + 1.0) // cfg.partial_interval_s)
        assert lo <= len(partials) <= hi and partials, \
            f"utt {uid}: {len(partials)} partials for {blen}s burst"
        # Partials grow; the final may be shorter than the last partial because its trailing
        # silence is trimmed.
        lens = [len(s.audio) for s in partials]
        assert lens == sorted(lens), "partials must grow"
        dur = finals[0].duration_s
        # burst + pre-roll (<=0.3 s) + kept trailing silence (<=0.3 s)
        assert blen - 0.1 <= dur <= blen + 0.7, f"utt {uid}: final {dur:.2f}s for {blen}s burst"
        print(f"utt {uid}: burst {blen:.1f}s -> {len(partials)} partials, final {dur:.2f}s")
    assert list(by_utt) == sorted(by_utt), "ids must be monotonic"

    # --- forced cut at max_segment_s with overlap
    cfg2 = AudioConfig(vad_backend="energy", silence_to_end_ms=500, max_segment_s=2.0,
                       overlap_s=0.5, partial_interval_s=10)
    out2: queue.Queue = queue.Queue()
    seg2 = Segmenter(cfg2, queue.Queue(), out2, VoiceActivityDetector(cfg2))
    long_sig = np.concatenate([noise(0.5), tone(4.5), noise(1.5)])
    for i in range(0, len(long_sig) - fs + 1, fs):
        seg2.process_frame(long_sig[i:i + fs])
    finals2 = [out2.get_nowait() for _ in range(out2.qsize())]
    # ~5.1 s of audio (pre-roll + 4.5 s + kept tail), 2 s cap, 0.5 s carried -> 2.0/2.0/2.0/rest
    assert all(s.is_final for s in finals2) and len(finals2) == 4, [s.duration_s for s in finals2]
    assert all(abs(s.duration_s - 2.0) < 0.05 for s in finals2[:3])
    assert len({s.utterance_id for s in finals2}) == 4, "each cut starts a new utterance id"
    ov = int(cfg2.overlap_s * sr)
    assert np.array_equal(finals2[0].audio[-ov:], finals2[1].audio[:ov]), "overlap must be carried"
    print("forced cut:", [round(s.duration_s, 2) for s in finals2])

    # --- queue policy: full out-queue drops partials, never finals
    out3: queue.Queue = queue.Queue(maxsize=2)
    seg3 = Segmenter(cfg, queue.Queue(), out3, VoiceActivityDetector(cfg))
    for f in [signal[i:i + fs] for i in range(0, int(4.5 * sr), fs)]:   # 1 s noise + 2.5 s burst + ...
        seg3.process_frame(f)
    items = [out3.get_nowait() for _ in range(out3.qsize())]
    assert any(s.is_final for s in items), "final must survive a full queue"
    print(f"queue policy: kept {[('F' if s.is_final else 'P') for s in items]}, "
          f"dropped partials={seg3.dropped_partials}")

    # --- threaded path + flush() (push-to-talk release mid-speech)
    fq: queue.Queue = queue.Queue()
    out4: queue.Queue = queue.Queue()
    seg4 = Segmenter(cfg, fq, out4, VoiceActivityDetector(cfg))
    for f in [signal[i:i + fs] for i in range(0, int(2.5 * sr), fs)]:   # stops mid-burst
        fq.put(f)
    seg4.start()
    seg4.flush()
    deadline = time.monotonic() + 3.0
    got: list[AudioSegment] = []
    while time.monotonic() < deadline and not any(s.is_final for s in got):
        try:
            got.append(out4.get(timeout=0.1))
        except queue.Empty:
            pass
    seg4.stop()
    assert got and got[-1].is_final and sum(s.is_final for s in got) == 1, got
    print(f"flush: {len(got) - 1} partials then final {got[-1].duration_s:.2f}s")

    # --- streamer degrades gracefully without hardware deps
    assert isinstance(AudioStreamer.list_devices(), list)
    print("audio self-test OK")


if __name__ == "__main__":
    _self_test()
