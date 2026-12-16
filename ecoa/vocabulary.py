"""
Custom vocabulary: hints for the model and deterministic post-correction.

A vocabulary entry is ``{"phrase": "Kubernetes", "heard_as": "cuber netes, kubernets"}``:

* every ``phrase`` is offered to the model up front - Whisper gets it in the initial prompt and
  as ``hotwords``; sherpa-onnx models have no text-prompt input, so they rely on the
  correction step only;
* every ``heard_as`` variant (comma/semicolon separated) is replaced by ``phrase`` in the
  final text, case-insensitively and on word boundaries; a phrase without variants still
  fixes its own capitalisation ("ecoa" -> "Ecoa").

:func:`foreground_project_hint` turns the title of the focused window into a project name
("main.py - Whisper - Visual Studio Code" -> "Whisper") to use as one more hint.
"""
from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass

_SPLIT_RE = re.compile(r"[,;\n]")


@dataclass(frozen=True)
class VocabEntry:
    phrase: str
    heard_as: tuple[str, ...] = ()


def parse_entries(raw: Iterable[dict] | None) -> list[VocabEntry]:
    """Config dicts -> entries (blank phrases dropped, variants trimmed and de-duplicated)."""
    out: list[VocabEntry] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        phrase = " ".join(str(item.get("phrase") or "").split())
        if not phrase:
            continue
        variants: list[str] = []
        for v in _SPLIT_RE.split(str(item.get("heard_as") or "")):
            v = " ".join(v.split())
            if v and v.lower() != phrase.lower() and v.lower() not in (x.lower() for x in variants):
                variants.append(v)
        out.append(VocabEntry(phrase, tuple(variants)))
    return out


def _pattern(text: str) -> str:
    # Whitespace inside a variant matches any run of spaces/hyphens ("cuber netes", "cuber-netes").
    parts = [re.escape(p) for p in text.split()]
    return r"[\s\-]+".join(parts)


def apply_corrections(text: str, entries: Iterable[VocabEntry]) -> str:
    """Replace misheard variants (and wrong capitalisation) with the canonical phrase."""
    if not text:
        return text
    pairs: list[tuple[str, str]] = []
    for e in entries:
        for v in e.heard_as:
            pairs.append((v, e.phrase))
        pairs.append((e.phrase, e.phrase))
    # Longest variants first so "cuber netes" wins over "netes".
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    for wrong, right in pairs:
        pat = re.compile(rf"(?<![\w'’]){_pattern(wrong)}(?![\w'’])", re.IGNORECASE | re.UNICODE)
        text = pat.sub(lambda _m, r=right: r, text)
    return text


def prompt_terms(entries: Iterable[VocabEntry], extra: Iterable[str] = ()) -> list[str]:
    """Distinct phrases to hint to the model (vocabulary first, then extra hints)."""
    seen: set[str] = set()
    terms: list[str] = []
    for t in [e.phrase for e in entries] + [str(x) for x in extra]:
        t = " ".join(t.split())
        if t and t.lower() not in seen:
            seen.add(t.lower())
            terms.append(t)
    return terms


# --------------------------------------------------------------------------- window title
#: Window-title suffixes that name the application, not the project.
_APP_SUFFIXES = (
    "visual studio code", "vs code", "cursor", "windsurf", "pycharm", "intellij idea",
    "webstorm", "rider", "clion", "goland", "android studio", "sublime text", "notepad++",
    "vim", "neovim", "github desktop", "windows terminal", "powershell", "terminal", "orca",
    "zed", "visual studio",
)
_FILE_RE = re.compile(r"^[\w.\-]+\.[a-z0-9]{1,5}$", re.IGNORECASE)
_SEP_RE = re.compile(r"\s+[-–—|]\s+")


def project_from_title(title: str) -> str | None:
    """Best-effort project / repository name from a window title, None if nothing useful."""
    title = " ".join((title or "").replace("●", " ").split()).strip(" *")
    if not title:
        return None
    parts = [p.strip(" *[]()") for p in _SEP_RE.split(title) if p.strip(" *[]()")]
    if not parts:
        return None
    app_last = parts[-1].lower() in _APP_SUFFIXES or any(parts[-1].lower().endswith(s) for s in _APP_SUFFIXES)
    if not app_last:
        return None                              # unknown app (browser, chat…): don't guess
    parts = parts[:-1]
    candidates = [p for p in parts if not _FILE_RE.match(p) and len(p) <= 60]
    if not candidates:
        return None
    name = candidates[-1]
    # "Whisper [WSL: Ubuntu]" / "repo (Workspace)" -> "Whisper"
    name = re.sub(r"\s*[\[(].*$", "", name).strip()
    return name or None


def foreground_window_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value
    except Exception:
        return ""


def foreground_project_hint() -> str | None:
    return project_from_title(foreground_window_title())
