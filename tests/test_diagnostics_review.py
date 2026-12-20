from types import SimpleNamespace

from ecoa.infrastructure.transcriber import Transcriber


def test_uncertain_transcript_review_uses_retained_segment_confidence():
    assert not Transcriber._has_uncertain_segments([
        SimpleNamespace(text=" palavras", avg_logprob=-0.3),
        SimpleNamespace(text="", avg_logprob=-4.0),
    ])
    assert Transcriber._has_uncertain_segments([
        SimpleNamespace(text=" palavra duvidosa", avg_logprob=-1.4),
    ])


def test_inference_diagnostics_contract_defaults_are_safe():
    from ecoa.application.contracts import TranscriptEvent

    event = TranscriptEvent(1, "olá", True)
    assert event.uncertain is False
    assert event.latency_ms == event.rtf == event.time_to_text_ms == 0.0
