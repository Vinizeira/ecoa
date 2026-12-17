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


def export_markdown(entries: Iterable[MeetingEntry], title: str = "Meeting transcript") -> str:
    """Format transcript entries as a local Markdown document."""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    body = "\n\n".join(f"> {line}" for line in export_text(entries).splitlines() if line)
    return f"# {title}\n\n_Exported {stamp}_\n\n{body}\n"
