"""Local detection of a sentence repeated with a small correction."""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher


@dataclass(frozen=True)
class CorrectionMatch:
    """A likely correction candidate; callers decide whether to replace or keep both."""

    previous_utterance_id: int
    previous_created_at: float
    previous_text: str
    previous_span_start: int
    previous_span_end: int
    corrected_text: str
    current_utterance_id: int
    current_created_at: float
    current_text: str
    current_span_start: int
    current_span_end: int
    current_residual_text: str
    source: str
    speaker: str
    timestamp: float


@dataclass(frozen=True)
class _Final:
    utterance_id: int
    created_at: float
    text: str
    source: str
    speaker: str
    timestamp: float


_WORD_RE = re.compile(r"[\wÀ-ÖØ-öø-ÿ]+(?:['’][\wÀ-ÖØ-öø-ÿ]+)*", re.UNICODE)
_SENTENCE_RE = re.compile(r"[^.!?]+(?:[.!?]+|$)")


def _words(text: str) -> list[str]:
    return [word.casefold() for word in _WORD_RE.findall(text)]


def _sentence_spans(text: str) -> list[tuple[int, int, str]]:
    spans = []
    for match in _SENTENCE_RE.finditer(text):
        sentence = match.group()
        left = len(sentence) - len(sentence.lstrip())
        right = len(sentence.rstrip())
        if _words(sentence):
            spans.append((match.start() + left, match.start() + right, sentence.strip()))
    return spans


def _is_small_sentence_edit(before: str, after: str) -> bool:
    old, new = _words(before), _words(after)
    if min(len(old), len(new)) < 6:
        return False
    matcher = SequenceMatcher(a=old, b=new, autojunk=False)
    changes = [block for block in matcher.get_opcodes() if block[0] != "equal"]
    equal = sum(block.size for block in matcher.get_matching_blocks())
    if len(changes) != 1:
        return False
    _, i1, i2, j1, j2 = changes[0]
    old_change, new_change = i2 - i1, j2 - j1
    return (
        1 <= old_change <= 2
        and 1 <= new_change <= 2
        and equal >= max(5, int(min(len(old), len(new)) * 0.8))
        and matcher.ratio() >= 0.80
    )


class RepetitionCorrectionSuggester:
    """Find adjacent, same-person sentence repeats with one small changed span.

    Detection is disabled by default, stays in memory, and never edits text itself.
    Exact repetitions and materially different sentences are left as separate finals.
    """

    def __init__(self, *, enabled: bool = False, window_s: float = 5.0) -> None:
        self.enabled = bool(enabled)
        self.window_s = max(0.0, float(window_s))
        self._last: _Final | None = None

    def reset(self) -> None:
        self._last = None

    @property
    def latest_utterance_id(self) -> int | None:
        return self._last.utterance_id if self._last is not None else None

    def rebase(
        self, *, utterance_id: int, created_at: float, text: str,
        source: str, speaker: str, timestamp: float,
    ) -> None:
        """Treat a replaced card as the latest final for the next correction."""
        self._last = _Final(int(utterance_id), float(created_at), " ".join((text or "").split()),
                            source, speaker, float(timestamp))

    def observe(
        self,
        text: str,
        *,
        utterance_id: int,
        created_at: float,
        source: str,
        speaker: str,
        timestamp: float,
        is_final: bool = True,
    ) -> CorrectionMatch | None:
        if not is_final:
            return None
        current = _Final(int(utterance_id), float(created_at), " ".join((text or "").split()),
                         source, speaker, float(timestamp))
        previous, self._last = self._last, current
        if not self.enabled or previous is None:
            return None
        if current.timestamp < previous.timestamp or current.timestamp - previous.timestamp > self.window_s:
            return None
        if (current.source, current.speaker) != (previous.source, previous.speaker):
            return None

        candidates: list[tuple[int, int, str, int, int]] = []
        for old_start, old_end, old_sentence in _sentence_spans(previous.text):
            for new_start, new_end, new_sentence in _sentence_spans(current.text):
                if _is_small_sentence_edit(old_sentence, new_sentence):
                    candidates.append((old_start, old_end, new_sentence, new_start, new_end))
        # Multiple matching sentence pairs are ambiguous; keep both finals.
        if len(candidates) != 1:
            return None
        start, end, replacement, current_start, current_end = candidates[0]
        return CorrectionMatch(
            previous_utterance_id=previous.utterance_id,
            previous_created_at=previous.created_at,
            previous_text=previous.text,
            previous_span_start=start,
            previous_span_end=end,
            corrected_text=replacement,
            current_utterance_id=current.utterance_id,
            current_created_at=current.created_at,
            current_text=current.text,
            current_span_start=current_start,
            current_span_end=current_end,
            current_residual_text=re.sub(
                r"\s+", " ",
                current.text[:current_start] + current.text[current_end:],
            ).strip(),
            source=current.source,
            speaker=current.speaker,
            timestamp=current.timestamp,
        )
