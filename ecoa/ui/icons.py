"""
Inline SVG icon set for the premium UI (pure Python, no Qt needed).

Every icon is a 24x24, stroke-based glyph (2 px stroke, round caps/joins) so the
whole set shares one optical weight - the same rules as Lucide/Feather, drawn
from scratch for Ecoa. The SVG text uses ``currentColor``; Qt's SVG
renderer does not resolve ``currentColor`` reliably, so :func:`svg_for` swaps it
for a concrete hex colour right before rendering (IconButton does this for each
hover / pressed / disabled state).

The very same markup is written to ``assets/icons/<name>.svg`` (see
``assets/README.md``); run ``py -m ecoa.ui.icons --write`` to regenerate
those files after editing this module.
"""
from __future__ import annotations

import sys
from pathlib import Path

_HEAD = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
    'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round">'
)
_TAIL = "</svg>"

#: name -> inner SVG markup (without the <svg> wrapper).
_BODIES: dict[str, str] = {
    # Filled-looking glyphs still use strokes plus fill="currentColor" on the shape.
    "play": '<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5z" '
            'fill="currentColor"/>',
    "pause": '<rect x="6" y="4.5" width="4" height="15" rx="1.2" fill="currentColor"/>'
             '<rect x="14" y="4.5" width="4" height="15" rx="1.2" fill="currentColor"/>',
    # Eraser: the "clear transcript" action (less destructive-looking than a trash can).
    "clear": '<path d="M20 20H9.5"/>'
             '<path d="M4.6 14.6l8.8-8.8a2 2 0 0 1 2.8 0l3 3a2 2 0 0 1 0 2.8L12 19.8a2 2 0 0 1-1.4.6H8.4'
             'a2 2 0 0 1-1.4-.6l-2.4-2.4a2 2 0 0 1 0-2.8z"/>'
             '<path d="M9 10.2l4.8 4.8"/>',
    "settings": '<circle cx="12" cy="12" r="3"/>'
                '<path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0'
                '-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.1-1.56 1.7 1.7 0 0 0'
                '-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.56-1.03H3'
                'a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.56-1.1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83'
                'l.06.06a1.7 1.7 0 0 0 1.87.34H9a1.7 1.7 0 0 0 1.03-1.56V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0'
                ' 1.03 1.56 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87'
                'V9a1.7 1.7 0 0 0 1.56 1.03H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.56 1.03z"/>',
    # Window with a right-hand side panel: "dock to screen edge" (Full mode).
    "dock": '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M15 4v16"/>'
            '<path d="M18 9h.01M18 12h.01"/>',
    # Rounded pill with a dot: "Focus" mode (compact floating pill).
    "focus": '<rect x="2.5" y="8" width="19" height="8" rx="4"/><circle cx="7" cy="12" r="1.2" '
             'fill="currentColor"/><path d="M11 12h6"/>',
    "close": '<path d="M18 6L6 18"/><path d="M6 6l12 12"/>',
    "copy": '<rect x="9" y="9" width="12" height="12" rx="2.5"/>'
            '<path d="M5 15H4.5A1.5 1.5 0 0 1 3 13.5v-9A1.5 1.5 0 0 1 4.5 3h9A1.5 1.5 0 0 1 15 4.5V5"/>',
    # Extras used by the tray icon, empty state and the "settled" confirmation tick.
    "mic": '<rect x="9" y="2.5" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/>'
           '<path d="M12 18v3.5"/>',
    # Push-pin: window position / anchor menu.
    "pin": '<path d="M12 21v-6"/><path d="M8.5 4h7l-1 6 3 3.2a.8.8 0 0 1-.6 1.3H7.1a.8.8 0 0 1-.6-1.3L9.5 10z"/>',
    "more": '<circle cx="5" cy="12" r="1.4" fill="currentColor"/><circle cx="12" cy="12" r="1.4" '
            'fill="currentColor"/><circle cx="19" cy="12" r="1.4" fill="currentColor"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
    "chevron-down": '<path d="M6 9l6 6 6-6"/>',
    "speaker": '<path d="M11 5L6 9H3v6h3l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/>'
               '<path d="M18.5 5.5a9 9 0 0 1 0 13"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
}

ICON_NAMES: tuple[str, ...] = tuple(_BODIES)


def svg_markup(name: str) -> str:
    """Full SVG document for ``name`` using ``currentColor`` (the asset-file form)."""
    return f"{_HEAD}{_BODIES[name]}{_TAIL}"


def svg_for(name: str, color: str) -> bytes:
    """SVG bytes for ``name`` with ``currentColor`` replaced by ``color`` (e.g. '#22D3EE')."""
    return svg_markup(name).replace("currentColor", color).encode("utf-8")


def write_assets(directory: Path | None = None) -> list[Path]:
    """Write every icon to ``assets/icons/<name>.svg``; returns the written paths."""
    out = directory or Path(__file__).with_name("assets") / "icons"
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name in ICON_NAMES:
        path = out / f"{name}.svg"
        path.write_text(svg_markup(name) + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":  # pragma: no cover - maintenance helper
    if "--write" in sys.argv:
        for p in write_assets():
            print(f"wrote {p}")
    else:
        # Self-test: every icon is well-formed XML and colour substitution works.
        import xml.etree.ElementTree as ET

        for n in ICON_NAMES:
            ET.fromstring(svg_markup(n))
            assert b"currentColor" not in svg_for(n, "#22D3EE"), n
        print(f"icons OK: {len(ICON_NAMES)} glyphs ({', '.join(ICON_NAMES)})")
