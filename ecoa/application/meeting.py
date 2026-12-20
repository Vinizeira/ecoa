"""Formatting helpers for locally exported meeting transcripts."""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

MeetingEntry = str | tuple[float, str]


def _lines(entries: Iterable[MeetingEntry]) -> list[str]:
    lines = []
    for entry in entries:
        if isinstance(entry, tuple):
            timestamp, text = entry
            text = str(text).strip()
            if text:
                lines.append(f"[{datetime.fromtimestamp(float(timestamp)).strftime('%H:%M')}] {text}")
        else:
            text = str(entry).strip()
            if text:
                lines.append(text)
    return lines


def export_text(entries: Iterable[MeetingEntry]) -> str:
    """Format confirmed transcript entries with their local times, preserving order."""
    return "\n".join(_lines(entries))


def _srt_time(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def export_srt(entries: Iterable[tuple[float, str]]) -> str:
    """Format timestamped entries as SubRip subtitles, timed from the first entry.

    shortcut: entries only carry the time each final was produced, so a cue starts there and
    lasts its reading time (~15 chars/s, 1.5-7 s) or until the next cue; store real utterance
    start/end times if cues must line up exactly with a recording.
    """
    items = [(float(ts), str(text).strip()) for ts, text in entries if str(text).strip()]
    if not items:
        return ""
    t0 = items[0][0]
    cues = []
    for i, (ts, text) in enumerate(items):
        start = ts - t0
        end = start + min(7.0, max(1.5, len(text) / 15.0))
        if i + 1 < len(items):
            end = max(start + 0.5, min(end, items[i + 1][0] - t0))
        cues.append(f"{i + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(cues)


def export_markdown(entries: Iterable[MeetingEntry], title: str = "Meeting transcript") -> str:
    """Format transcript entries as a local Markdown document."""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    body = "\n\n".join(f"> {line}" for line in export_text(entries).splitlines() if line)
    return f"# {title}\n\n_Exported {stamp}_\n\n{body}\n"
