# Ecoa premium UI assets

`icons/*.svg` hold the icon set used by the premium UI. These files are reference copies:
at runtime the same markup is inlined from `ecoa/ui/icons.py` and rendered with
`QSvgRenderer`, so the app needs no files on disk.

- Grid: 24×24 viewBox, 2 px stroke, round caps and joins. That matches the optical weight of
  Lucide/Feather, but every glyph here was drawn for Ecoa.
- Colour: `stroke="currentColor"` (plus `fill="currentColor"` on solid shapes).
  `icons.svg_for(name, "#RRGGBB")` swaps in the real colour before rendering, because Qt's SVG
  renderer does not resolve `currentColor` reliably.
- Glyphs: `play`, `pause`, `clear` (eraser), `settings`, `dock` (window with side panel = Full
  view), `focus` (pill = Focus mode), `close`, `copy`, `mic` (tray icon), `check` (shown when a
  final transcript settles).
- `mascot/ecoa-bat-<state>.svg`: the bat mascot (states idle, listening, speaking, processing,
  success, error, sleeping, waving, peek, hanging), rendered by `ecoa/ui/mascot.py`. If a file is
  missing the UI paints a simple placeholder bat instead. `ecoa-icon.png` is the tray icon.
- To regenerate the files after editing `icons.py`, run `py -m ecoa.ui.icons --write`.
