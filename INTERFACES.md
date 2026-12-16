# Ecoa — architecture and module contracts

Ecoa is a Windows-first desktop application, so its architecture is a local modular
monolith rather than a web/API application. Python supports the same separation used in
Java: packages define boundaries, `Protocol` defines ports, and dataclasses carry typed
contracts. Use these dependency rules:

```
domain <- application <- infrastructure
                   ^                 ^
                   └── presentation ┘
                         ^
                    composition root
```

- `ecoa/domain/` contains deterministic business rules with no Qt, OS, network, or model
  runtime dependencies. Transcript cleanup and vocabulary rules live here.
- `ecoa/application/` contains use cases, inward-facing ports, and typed pipeline contracts.
  Settings are typed here without persistence or environment access. Use cases depend on
  domain rules and ports, never on concrete adapters.
- `ecoa/infrastructure/` contains audio capture, speech-model, GPU, persistence, input,
  update, AI, OS-specific adapters, and JSON/environment-backed configuration. Root-level
  modules with the same names are temporary compatibility imports.
- `ecoa/presentation/` and `ecoa/ui/` are presentation. They render state and translate user actions;
  they do not own speech or persistence rules.
- `ecoa/runtime/orchestrator.py` coordinates runtime services and worker threads through
  application contracts and injected ports.
- `ecoa/main.py` is the composition root: it loads configuration, constructs adapters and
  presentation, then wires them to the runtime coordinator. `run.py` remains the thin entry point.
- `ecoa/application/settings.py` defines configuration models; `ecoa/infrastructure/configuration.py`
  and `ecoa/infrastructure/paths.py` implement persistence and platform-specific paths.
- `ecoa/config.py` is a compatibility facade for older imports and its legacy load/save API.
- `ecoa/gui.py` is a compatibility import for `ecoa/presentation/overlay.py`.

Use dataclasses for data crossing a layer or thread boundary, not one DTO class per function.
Introduce a `Protocol` when an application use case needs an external capability; put its
implementation in infrastructure and provide it at the composition root. Keep compatibility
imports temporarily when moving existing public module paths, and remove them only after
callers have migrated.

The runtime coordinator and composition root are separate; runtime dependencies are supplied
through application ports where they cross persistence boundaries. Compatibility facades remain
for older imports while callers migrate.
Python modules use `from __future__ import annotations`.

## Threads & queues

```
[PortAudio callback thread] --frames--> audio_q (queue.Queue[np.ndarray], bounded)
[Segmenter thread]  reads audio_q, runs VAD, emits AudioSegment --> segment_q (bounded)
[Inference thread]  reads segment_q, Transcriber -> TextCleaner -> TranscriptEvent
                     --> Qt signal (thread-safe) --> OverlayGUI  (GUI thread)
                     --> TextTyper (typing mode, finals only)   (own worker thread)
                     --> HistoryStore (finals only)
[pynput listener thread] HotkeyManager -> callbacks -> Qt signals / orchestrator methods
```
All cross-thread calls into the GUI go through Qt signals; never touch widgets off the GUI thread.

## Shared contracts — `ecoa/application/contracts.py`
`AudioSegment`, `TranscriptEvent`, `AppState`, and `StatusEvent` are typed pipeline contracts.
`ecoa/events.py` remains a compatibility import path for callers not yet migrated.

## Transcript use case — `ecoa/application/process_transcript.py`
`ProcessTranscript` applies domain text cleanup and vocabulary corrections, then invokes the
optional final-text cleanup port. It receives data and dependencies; it does not access Qt,
the filesystem, or the network.

## Class contracts

### `ecoa/infrastructure/audio.py` (worker A)
```python
class AudioStreamer:
    def __init__(self, cfg: AudioConfig, on_level: Callable[[float], None] | None = None,
                 on_error: Callable[[str], None] | None = None): ...
    frames: "queue.Queue[np.ndarray]"     # float32 mono, len == sample_rate*frame_ms/1000
    def start(self) -> None               # opens sd.InputStream (blocksize = frame size)
    def stop(self) -> None
    @property running -> bool
    dropped_frames: int                   # counter for back-pressure telemetry
    @staticmethod list_devices() -> list[dict]
    # Must: never block/allocate heavily in callback; on queue full drop OLDEST frame;
    # compute RMS level (0..1) per frame and call on_level (throttled ~20 Hz);
    # watchdog: if no callback for 2 s while running, or sd raises, call on_error and
    # try to reopen (default device) with exponential backoff up to 5 tries.

class VoiceActivityDetector:
    def __init__(self, cfg: AudioConfig): ...   # webrtcvad if importable, else energy RMS
    def is_speech(self, frame: np.ndarray) -> bool
    backend: str                                 # "webrtc" | "energy"

class Segmenter(threading.Thread):
    def __init__(self, cfg: AudioConfig, frames: queue.Queue, out: queue.Queue,
                 vad: VoiceActivityDetector): ...
    def stop(self) -> None
    def flush(self) -> None   # force-close current utterance as final (push-to-talk release)
    # State machine SILENCE -> SPEECH -> (trailing silence) -> emit final.
    # pre-roll ring buffer; while SPEECH emit partial AudioSegment every partial_interval_s
    # containing the whole utterance so far (is_final=False); on silence_to_end emit final;
    # on max_segment_s force a final cut and carry overlap_s into the next utterance.
    # Drop utterances < min_speech_ms. Segment ids monotonic; partials share the utterance id.
    # When out queue is full: drop pending PARTIALS first, never finals.
```

### `ecoa/infrastructure/transcriber.py` / `ecoa/domain/text_cleaner.py` (worker B)
```python
class Transcriber:
    def __init__(self, cfg: ModelConfig, on_status: Callable[[StatusEvent], None] | None = None): ...
    def load(self) -> None          # blocking; resolves device "auto" (cuda if ctranslate2
                                    # reports devices else cpu), falls back cuda->cpu int8 on error
    def warmup(self) -> None        # 1 s of silence through the model (first-call latency)
    def transcribe(self, seg: AudioSegment, prompt: str | None = None) -> TranscriptEvent
    # partial: beam_size=cfg.beam_size, without_timestamps, vad_filter False, condition_on_previous_text False
    # final:   beam_size=cfg.final_beam_size, vad_filter=cfg.use_internal_vad
    # Fills latency_ms (inference time) and rtf (inference / audio duration).
    # Language: detect once on first final with enough audio then lock it (unless cfg.language set).
    # Hallucination guards: drop segments with no_speech_prob>0.6 and avg_logprob<-1,
    # and known phantom phrases ("Obrigado.", "Thank you.", "Legendas pela comunidade..."
    # "Subtitles by", "♪") when audio RMS is low.

class TextCleaner:
    def clean(self, text: str, previous: str = "") -> str
    # collapse whitespace; remove filler words (configurable list, pt + en: "é...", "ãh", "uh", "um", "hmm");
    # remove immediate repeated words/phrases ("eu eu eu" -> "eu", "I think I think" -> "I think");
    # strip overlap duplication vs `previous` (longest suffix/prefix word overlap);
    # fix spacing around punctuation; capitalize sentence starts (and after .?!);
    # ensure terminal punctuation on finals; standalone "i" -> "I" (English).
    # Pure stdlib (re). Include `if __name__ == "__main__":` self-test with asserts.
```

### gui.py (worker C)
```python
class OverlayGUI(QWidget):
    # signals (connect from main): requestToggleListen, requestToggleMode, requestQuit,
    #                              requestCopyLast, requestClear
    def __init__(self, cfg: UIConfig): ...
    # Thread-safe slots (main connects Qt signals to these):
    def on_transcript(self, ev: TranscriptEvent) -> None   # partial = grey italic tail, final = committed white
    def on_level(self, rms: float) -> None                 # animated mic level meter
    def on_state(self, st: StatusEvent) -> None            # pill: Loading/Ready/Listening/Processing/Error
    def set_mode(self, mode: str) -> None                  # "overlay" | "typing" badge
    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None
    # Frameless, Qt.WindowType.WindowStaysOnTopHint | Tool, translucent background, rounded
    # dark card, opacity cfg.opacity, draggable, remembers position (QSettings), tray icon
    # (QSystemTrayIcon with menu: Listen/Mode/Show-Hide/Copy last/Quit), right-click context menu.
    # Must NOT steal focus: WA_ShowWithoutActivating + WindowDoesNotAcceptFocus.
    # Keep at most cfg.max_lines of text; auto-scroll. Pulsing red dot while listening.
```

### `ecoa/infrastructure/typer.py` / `hotkeys.py` / `storage.py` (worker D)
```python
class TextTyper:
    def __init__(self, method: str = "paste"): ...   # "paste" | "type"
    def type_text(self, text: str) -> None   # non-blocking: enqueues to its own worker thread
    def stop(self) -> None
    # paste: save clipboard (pyperclip if available else Qt-free fallback), set text, send
    # ctrl+v (cmd+v on macOS) via pynput.keyboard.Controller, restore clipboard after ~150 ms.
    # type: Controller.type() in small chunks. Adds leading space when appending consecutive finals.

class HotkeyManager:
    def __init__(self, cfg: HotkeyConfig): ...
    def on(self, action: str, callback: Callable[[], None]) -> None
        # actions: "toggle_listen", "toggle_mode", "toggle_visibility",
        #          "ptt_press", "ptt_release"
    def start(self) -> None ; def stop(self) -> None
    # GlobalHotKeys for toggles; push-to-talk needs press AND release -> keyboard.Listener
    # with HotKey parsing + canonical(); debounce; callbacks must be quick (they run on
    # pynput thread) — never raise into pynput.

class HistoryStore:
    def __init__(self, db_path: Path): ...  # sqlite3, check_same_thread=False + threading.Lock, WAL
    def add(self, ev: TranscriptEvent, mode: str) -> int
    def recent(self, limit: int = 50) -> list[dict]
    def search(self, query: str, limit: int = 50) -> list[dict]
    def export_json(self, path: Path) -> int
    def close(self) -> None
```
