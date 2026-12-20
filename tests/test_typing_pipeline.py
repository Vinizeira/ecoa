"""Typing mode must type exactly what the overlay shows, and never lose a final.

No window, keyboard, clipboard or model is involved: a fake model feeds the real
``Orchestrator._inference_loop`` / ``_process`` and the real ``TextTyper`` writes into a
fake text field.
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from ecoa.infrastructure import typer as typer_mod  # noqa: E402
from ecoa.application.process_transcript import ProcessTranscript  # noqa: E402
from ecoa.config import AppConfig  # noqa: E402
from ecoa.application.contracts import AudioSegment, TranscriptEvent  # noqa: E402
from ecoa.main import Orchestrator, QtBridge  # noqa: E402
from ecoa.domain.text_cleaner import TextCleaner  # noqa: E402
from ecoa.domain.corrections import RepetitionCorrectionSuggester  # noqa: E402
from ecoa.infrastructure.typer import TextTyper  # noqa: E402


class _Field:
    def __init__(self) -> None:
        self.text, self.clip = "", ""

    def put(self, s: str) -> None:
        self.text += s


class _Key:
    ctrl = cmd = backspace = "K"
    ctrl_l = ctrl_r = alt = alt_l = alt_r = alt_gr = shift = shift_l = shift_r = None


class _Ctl:
    def __init__(self, field: _Field) -> None:
        self.f, self.mod = field, False

    def press(self, k: str) -> None:
        if k == "K" and not self.mod:
            self.f.text = self.f.text[:-1]
        elif k == "v":
            self.f.put(self.f.clip)

    def release(self, k: str) -> None:
        pass

    def type(self, t: str) -> None:
        self.f.put(t)

    def pressed(self, m: str):
        ctl = self

        class C:
            def __enter__(s) -> None:
                ctl.mod = True

            def __exit__(s, *a) -> None:
                ctl.mod = False
        return C()


class _Clip:
    backend, available = "fake", True

    def __init__(self, field: _Field) -> None:
        self.f = field

    def get(self):
        return None

    def set(self, t: str) -> bool:
        self.f.clip = t
        return True


class _FakeModel:
    """Returns a scripted text per utterance id (finals and partials)."""

    def __init__(self, script: dict[int, str]) -> None:
        self.script, self.hint_terms = script, []
        self.loaded = True
        self.label = "fake"
        self.cfg = types.SimpleNamespace(model_size="fake")

    def transcribe(self, seg: AudioSegment, prompt=None) -> TranscriptEvent:
        text = self.script[seg.utterance_id]
        if not seg.is_final:
            text = text[: max(1, len(text) // 2)]            # a cut-off partial
        return TranscriptEvent(seg.utterance_id, text, seg.is_final, language="pt", audio_s=1.0, rtf=0.1)


def _build(mode: str = "typing", partials: bool = True):
    field = _Field()
    orch = Orchestrator.__new__(Orchestrator)
    cfg = AppConfig()
    cfg.model.idle_unload_min = 0
    orch.cfg, orch.mode = cfg, mode
    orch.bridge = QtBridge()
    orch.segment_q = queue.Queue(maxsize=16)
    orch._ready, orch._stop = threading.Event(), threading.Event()
    orch._lock = threading.RLock()
    orch._final_context_lock = threading.RLock()
    orch._final_texts = []
    orch._last_final_utterance_id = None
    orch.correction_suggester = RepetitionCorrectionSuggester(
        enabled=cfg.text.correction_suggestions
    )
    orch._busy, orch._listening, orch._ptt_active = False, True, False
    orch._partials_enabled, orch._slow_streak = partials, 0
    orch._last_final, orch._last_final_text = "", None
    orch._project_hint, orch._ai_notice_at = None, 0.0
    orch._last_speech, orch._last_activity, orch._idle_timer = time.monotonic(), time.monotonic(), None
    orch.cleaner = TextCleaner()
    orch.cleaner.remove_fillers = False
    orch.vocab = []
    orch.transcript_processor = ProcessTranscript(orch.cleaner, orch.vocab)
    orch.store = types.SimpleNamespace(add=lambda ev, mode: None)
    orch.transcriber = _FakeModel({})
    t = TextTyper("paste")
    t._ctl, t._kb, t._clipboard = _Ctl(field), types.SimpleNamespace(Key=_Key), _Clip(field)
    t._release_modifiers = lambda: None
    orch.typer = t
    overlay: list[str] = []
    orch.bridge.transcript.connect(lambda ev: overlay.append(ev.text) if ev.is_final else None,
                                   type=__import__("PyQt6.QtCore", fromlist=["Qt"]).Qt.ConnectionType.DirectConnection)
    return orch, field, overlay


def _seg(uid: int, final: bool) -> AudioSegment:
    return AudioSegment(uid, np.zeros(16000, np.float32), final)


def _drain(orch: Orchestrator, field: _Field, expect_overlay: int, overlay: list[str]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and len(overlay) < expect_overlay:
        time.sleep(0.02)
    while time.monotonic() < deadline and not orch.typer._q.empty():
        time.sleep(0.02)
    time.sleep(0.4)                                          # let the typer finish the last paste
    orch._stop.set()
    orch.typer.stop()


SCRIPT = {1: "Olá, pessoal. Hoje eu quero falar sobre o planejamento.",
          2: "Precisamos revisar o orçamento do projeto.",
          3: "Enviar o relatório para o cliente até sexta."}


def test_no_final_lost_while_model_is_loading(monkeypatch=None) -> None:
    orch, field, overlay = _build()
    orch.transcriber = _FakeModel(SCRIPT)
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    # The user starts talking while the model is still loading: partials AND finals queue up.
    for uid in SCRIPT:
        orch.segment_q.put(_seg(uid, False))
        orch.segment_q.put(_seg(uid, True))
    time.sleep(0.5)
    assert overlay == [] and field.text == ""               # nothing consumed before the model is ready
    assert orch.segment_q.qsize() >= len(SCRIPT)            # finals still waiting, not dropped
    orch._ready.set()                                        # model finished loading
    _drain(orch, field, len(SCRIPT), overlay)
    assert overlay == list(SCRIPT.values())
    assert field.text == " ".join(SCRIPT.values())           # typed text == overlay finals


def test_typed_text_equals_overlay_and_never_types_partials() -> None:
    orch, field, overlay = _build()
    orch.transcriber = _FakeModel(SCRIPT)
    orch._ready.set()
    seen: list[str] = []
    real = orch.typer._inject
    orch.typer._inject = lambda text: (seen.append(text), real(text))[1]
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    for uid in SCRIPT:
        orch.segment_q.put(_seg(uid, False))
        time.sleep(0.15)                                     # let the partial be processed
        orch.segment_q.put(_seg(uid, True))
    _drain(orch, field, len(SCRIPT), overlay)
    assert field.text == " ".join(overlay)
    assert overlay == list(SCRIPT.values())
    assert all(s in SCRIPT.values() or s.strip() in SCRIPT.values() for s in seen)  # only finals injected


def test_overlay_mode_types_nothing() -> None:
    orch, field, overlay = _build(mode="overlay")
    orch.transcriber = _FakeModel(SCRIPT)
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    orch.segment_q.put(_seg(1, True))
    _drain(orch, field, 1, overlay)
    assert overlay == [SCRIPT[1]] and field.text == ""


def test_spoken_edit_words_remain_ordinary_dictation() -> None:
    phrase = "Ecoa, desfazer."
    orch, field, overlay = _build()
    orch.transcriber = _FakeModel({4: phrase})
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    orch.segment_q.put(_seg(4, True))
    _drain(orch, field, 1, overlay)
    assert overlay == [phrase]
    assert field.text == phrase


def test_meeting_finals_are_never_typed_and_include_speaker() -> None:
    orch, field, overlay = _build(mode="typing")
    orch.cfg.ui.meeting_mode = True
    orch.speaker_tracker = types.SimpleNamespace(label=lambda _samples, _started: "Ana")
    phrase = "Ecoa, desfazer."
    orch.transcriber = _FakeModel({1_000_001: phrase})
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    orch.segment_q.put(AudioSegment(
        1_000_001,
        np.zeros(16000, np.float32),
        True,
        source="loopback",
        started_wall_at=time.time(),
    ))
    _drain(orch, field, 1, overlay)
    assert overlay == ["Ana: " + phrase]
    assert field.text == ""


def test_meeting_microphone_speech_is_never_swallowed_as_an_edit_command() -> None:
    phrase = "Ecoa, desfazer."
    orch, field, overlay = _build(mode="typing")
    orch.cfg.ui.meeting_mode = True
    orch.speaker_tracker = types.SimpleNamespace(label=lambda _samples, _started: "Ana")
    orch.transcriber = _FakeModel({5: phrase})
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    orch.segment_q.put(_seg(5, True))
    _drain(orch, field, 1, overlay)
    assert overlay == ["Você: " + phrase]
    assert field.text == ""


def test_slow_partials_are_paced_but_finals_never_skipped() -> None:
    orch, field, overlay = _build(mode="overlay")
    model = _FakeModel(SCRIPT)
    real = model.transcribe
    model.transcribe = lambda seg, prompt=None: (time.sleep(0.3), real(seg, prompt))[1]
    orch.transcriber = model
    partials: list[float] = []
    orch.bridge.transcript.connect(lambda ev: None if ev.is_final else partials.append(time.monotonic()),
                                   type=__import__("PyQt6.QtCore", fromlist=["Qt"]).Qt.ConnectionType.DirectConnection)
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    for _ in range(12):                                      # a partial every 100 ms, each costs 300 ms
        orch.segment_q.put(_seg(1, False))
        time.sleep(0.1)
    orch.segment_q.put(_seg(1, True))
    _drain(orch, field, 1, overlay)
    assert overlay == [SCRIPT[1]]
    assert all(b - a >= 0.55 for a, b in zip(partials, partials[1:])), partials   # rests ~as long as it ran


class _FakeSegmenter:
    """Mid-utterance at release; flush() hands the final over a bit later, like the real thread."""
    SPEECH, SILENCE = "speech", "silence"

    def __init__(self, orch: Orchestrator, uid: int, keep_talking: bool = False) -> None:
        self.orch, self.uid, self.state, self._utt_id = orch, uid, self.SPEECH, uid
        self.keep_talking = keep_talking

    def flush(self) -> None:
        def finalize() -> None:
            self.orch.segment_q.put(_seg(self.uid, True))   # final is queued before SILENCE
            self.state = self.SILENCE
            if self.keep_talking:                            # new speech right after release
                self.state, self._utt_id = self.SPEECH, self.uid + 1
        threading.Timer(0.1, finalize).start()


def test_push_to_talk_release_right_after_speaking_types_the_final_once() -> None:
    orch, field, overlay = _build(mode="overlay")
    orch.transcriber = _FakeModel(SCRIPT)
    orch.segmenter = _FakeSegmenter(orch, 1)
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    orch._on_ptt_press()                                     # forces typing mode
    orch.segment_q.put(_seg(1, False))                       # a partial while speaking
    time.sleep(0.15)
    orch._on_ptt_release()                                   # user stops right after speaking
    _drain(orch, field, 1, overlay)
    assert overlay == [SCRIPT[1]]
    assert field.text == SCRIPT[1]                           # typed exactly once
    assert orch.mode == "overlay"                            # mode restored after the final


if __name__ == "__main__":
    test_no_final_lost_while_model_is_loading()
    test_typed_text_equals_overlay_and_never_types_partials()
    test_overlay_mode_types_nothing()
    print("ok")


def test_speech_after_ptt_release_does_not_hold_typing_mode() -> None:
    orch, field, overlay = _build(mode="overlay")
    orch.transcriber = _FakeModel(SCRIPT)
    orch.segmenter = _FakeSegmenter(orch, 1, keep_talking=True)
    orch._ready.set()
    threading.Thread(target=orch._inference_loop, daemon=True).start()
    orch._on_ptt_press()
    orch._on_ptt_release()
    _drain(orch, field, 1, overlay)
    deadline = time.monotonic() + 3                          # well under the 10 s cap
    while orch.mode != "overlay" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert field.text == SCRIPT[1]
    assert orch.mode == "overlay"                            # the next utterance is not typed
