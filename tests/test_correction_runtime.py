from __future__ import annotations

from types import SimpleNamespace
import threading

from ecoa.application.settings import AppConfig
from ecoa.domain.corrections import RepetitionCorrectionSuggester
from ecoa.runtime.orchestrator import Orchestrator


class _Signal:
    def __init__(self):
        self.values = []

    def emit(self, value, *rest):
        self.values.append((value, *rest))


class _MemoryStore:
    def __init__(self):
        self.rows = {}

    def add(self, ev, _mode, **_kwargs):
        self.rows[ev.created_at] = ev.text
        return len(self.rows)

    def replace_text(self, created_at, text):
        if created_at not in self.rows:
            return False
        self.rows[created_at] = text
        return True

    def replace_texts(self, updates):
        if any(created_at not in self.rows for created_at, _ in updates):
            return False
        for created_at, text in updates:
            self.rows[created_at] = text
        return True


def _runtime(*, meeting=False, speaker="Ana"):
    orch = Orchestrator.__new__(Orchestrator)
    orch.cfg = AppConfig()
    orch.cfg.ui.meeting_mode = meeting
    orch.cfg.text.correction_suggestions = True
    orch.correction_suggester = RepetitionCorrectionSuggester(enabled=True)
    orch.bridge = SimpleNamespace(
        toast=_Signal(), correction_candidate=_Signal(), correction_applied=_Signal(),
        correction_undone=_Signal(), transcript=_Signal(),
    )
    orch.transcriber = SimpleNamespace(
        transcribe=lambda seg, prompt=None: SimpleNamespace(
            utterance_id=seg.utterance_id, text=seg.text, is_final=True, language="en",
            source="mic", speaker="You", time_to_text_ms=0, created_at=seg.started_at,
            rtf=0.0, audio_s=1.0, latency_ms=1.0,
        ),
        hint_terms=[],
    )
    orch.transcript_processor = SimpleNamespace(execute=lambda ev, **kwargs: ev)
    orch.speaker_tracker = SimpleNamespace(label=lambda *_: speaker)
    orch._refresh_hints = lambda: None
    orch._adapt_to_load = lambda _ev: None
    orch._emit_status = lambda *_args, **_kwargs: None
    orch._touch = lambda: None
    orch._last_final = ""
    orch._final_texts = []
    orch._final_context_lock = threading.RLock()
    orch._last_final_text = None
    orch._last_final_at = 0
    orch._listening = True
    orch.mode = "overlay"
    orch.typer = SimpleNamespace(finalize_partial=lambda *_: None)
    orch.store = _MemoryStore()
    return orch


def _segment(text, at, *, source="mic", utterance_id=1):
    return SimpleNamespace(
        is_final=True, text=text, source=source, utterance_id=utterance_id,
        started_at=at, started_wall_at=at, emitted_at=at, audio=None,
    )


def test_runtime_emits_candidate_without_changing_either_transcript():
    orch = _runtime()
    orch._process(_segment("We should meet at the station tomorrow morning.", 1.0))
    orch._process(_segment("We should meet at the station tomorrow evening.", 2.0, utterance_id=2))

    assert [e.text for (e,) in orch.bridge.transcript.values] == [
        "We should meet at the station tomorrow morning.",
        "We should meet at the station tomorrow evening.",
    ]
    match, = orch.bridge.correction_candidate.values[-1]
    assert match.previous_utterance_id == 1
    assert match.current_utterance_id == 2


def test_explicit_replace_and_undo_only_update_matched_spans():
    orch = _runtime()
    old = "We should meet at the station tomorrow morning. Then call the hotel."
    new = "We should meet at the station tomorrow evening. Also, bring an umbrella."
    orch._process(_segment(old, 1.0))
    orch._process(_segment(new, 2.0, utterance_id=2))
    match, = orch.bridge.correction_candidate.values[-1]

    assert orch.apply_correction(match)
    assert orch.store.rows[1.0] == "We should meet at the station tomorrow evening. Then call the hotel."
    assert orch.store.rows[2.0] == "Also, bring an umbrella."
    assert orch.bridge.correction_applied.values[-1] == (match,)

    orch._process(_segment("We should meet at the station tomorrow night.", 3.0,
                           utterance_id=3))
    next_match, = orch.bridge.correction_candidate.values[-1]
    assert next_match.previous_utterance_id == 1

    assert orch.undo_correction(match)
    assert orch.store.rows == {
        1.0: old, 2.0: new, 3.0: "We should meet at the station tomorrow night."
    }
    assert orch.bridge.correction_undone.values[-1] == (match,)


def test_meeting_speakers_are_isolated_and_typing_never_rewrites_prior_output():
    orch = _runtime(meeting=True, speaker="Ana")
    orch._process(_segment("We should meet at the station tomorrow morning.", 1.0,
                           source="loopback"))
    orch.speaker_tracker.label = lambda *_: "Bia"
    orch._process(_segment("We should meet at the station tomorrow evening.", 2.0,
                           source="loopback", utterance_id=2))
    assert orch.bridge.correction_candidate.values == []

    typing = _runtime()
    typing.mode = "typing"
    typing._process(_segment("We should meet at the station tomorrow morning.", 1.0))
    typing._process(_segment("We should meet at the station tomorrow evening.", 2.0,
                             utterance_id=2))
    assert typing.bridge.correction_candidate.values == []
    assert len(typing.bridge.transcript.values) == 2


def test_meeting_residual_keeps_the_matching_speaker_label_in_history():
    orch = _runtime(meeting=True, speaker="Ana")
    old = "Let's review the quarterly plan together this morning. Then check the budget."
    new = "Let's review the quarterly plan together this evening. Also invite Maya."
    orch._process(_segment(old, 1.0, source="loopback"))
    orch._process(_segment(new, 2.0, source="loopback", utterance_id=2))
    match, = orch.bridge.correction_candidate.values[-1]

    assert orch.apply_correction(match)
    assert orch.store.rows[1.0] == "Ana: Let's review the quarterly plan together this evening. Then check the budget."
    assert orch.store.rows[2.0] == "Ana: Also invite Maya."


def test_ui_wiring_applies_candidate_and_keeps_undo_contract():
    from ecoa.main import _apply_correction_candidate
    calls = []
    orch = SimpleNamespace(apply_correction=lambda value: calls.append(value))
    match = SimpleNamespace(source="mic", speaker="You", previous_text="Old sentence.",
                            previous_span_start=0, previous_span_end=14,
                            corrected_text="New sentence.")
    _apply_correction_candidate(orch, match)
    assert calls == [match]
