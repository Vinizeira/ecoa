from __future__ import annotations

from ecoa.application.contracts import TranscriptEvent
from ecoa.application.process_transcript import ProcessTranscript
from ecoa.domain.text_cleaner import TextCleaner
from ecoa.domain.vocabulary import parse_entries


def test_final_transcript_runs_domain_rules_then_final_cleanup() -> None:
    processor = ProcessTranscript(
        TextCleaner(language="pt"),
        parse_entries([{"phrase": "Kubernetes", "heard_as": "kubernets"}]),
    )
    event = TranscriptEvent(utterance_id=1, text="é... eu uso kubernets", is_final=True, language="pt")
    cleanup_calls: list[tuple[str, str | None]] = []

    def cleanup(text: str, language: str | None) -> str:
        cleanup_calls.append((text, language))
        return text + " Revisado."

    result = processor.execute(event, is_final=True, final_cleanup=cleanup)

    assert result.text == "Eu uso Kubernetes. Revisado."
    assert cleanup_calls == [("Eu uso Kubernetes.", "pt")]


def test_partial_transcript_skips_final_cleanup_and_previous_overlap() -> None:
    processor = ProcessTranscript(
        TextCleaner(language="pt"),
        parse_entries([{"phrase": "Kubernetes", "heard_as": "kubernets"}]),
    )
    event = TranscriptEvent(utterance_id=2, text="kubernets agora", is_final=False, language="pt")
    cleanup_calls: list[str] = []

    result = processor.execute(
        event,
        previous_text="Kubernetes agora",
        is_final=False,
        final_cleanup=lambda text, _language: cleanup_calls.append(text) or text,
    )

    assert result.text == "Kubernetes agora"
    assert cleanup_calls == []


def test_audio_and_transcript_events_keep_source_tags() -> None:
    import numpy as np

    from ecoa.application.contracts import AudioSegment

    mic = AudioSegment(1, np.zeros(1600, np.float32), True)
    loopback = AudioSegment(
        1_000_001,
        np.zeros(1600, np.float32),
        True,
        source="loopback",
    )

    assert mic.source == "mic"
    assert loopback.source == "loopback"
    assert mic.utterance_id != loopback.utterance_id


def test_legacy_imports_still_resolve_to_domain_services() -> None:
    from ecoa.postprocess import TextCleaner as LegacyTextCleaner
    from ecoa.vocabulary import parse_entries as legacy_parse_entries

    assert LegacyTextCleaner is TextCleaner
    assert legacy_parse_entries is parse_entries
