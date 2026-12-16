"""Application use case for turning raw inference output into display-ready text."""
from __future__ import annotations

from collections.abc import Sequence

from ecoa.domain.text_cleaner import TextCleaner
from ecoa.domain.vocabulary import VocabEntry, apply_corrections
from .ports import FinalTextCleanup
from .contracts import TranscriptEvent


class ProcessTranscript:
    """Apply deterministic transcript rules and optional cleanup to an inference result."""

    def __init__(self, cleaner: TextCleaner, vocabulary: Sequence[VocabEntry]) -> None:
        self._cleaner = cleaner
        self._vocabulary = tuple(vocabulary)

    def execute(
        self,
        event: TranscriptEvent,
        *,
        previous_text: str = "",
        is_final: bool,
        final_cleanup: FinalTextCleanup | None = None,
    ) -> TranscriptEvent:
        self._cleaner.language = event.language
        event.text = self._cleaner.clean(
            event.text,
            previous=previous_text if is_final else "",
            is_final=is_final,
        )
        if event.text and self._vocabulary:
            event.text = apply_corrections(event.text, self._vocabulary)
        if is_final and event.text and final_cleanup is not None:
            event.text = final_cleanup(event.text, event.language)
        return event
