"""
Design tokens, palettes and the QSS template engine for the premium UI.

Why a template engine?  Qt Style Sheets have no variables, so ``styles.qss`` is
written with ``{{token}}`` placeholders and :func:`render_qss` substitutes them
from the active :class:`Theme`. Everything here is pure Python (no Qt import at
module level) so the token check can run on machines without PyQt6::

    py -m ecoa.ui.theme        # renders all themes, fails on unreplaced tokens

Painted widgets (waveform, status dot, glass panels) do not go through QSS; they
read colours from :func:`current_theme` and subscribe to changes with
:func:`subscribe`, so a theme switch repaints everything coherently.

Colour model: each palette entry is an ``(r, g, b, a)`` tuple, a 0..255. Glass
surfaces are translucent; their alpha is scaled by the user's opacity setting
(``Theme.opacity``) so the "Opacity" slider in Settings previews live.
"""
from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

RGBA = tuple[int, int, int, int]

def resource_path(*parts: str) -> Path:
    """Absolute path of a bundled resource, from source *and* from a PyInstaller build.

    Source tree: relative to the repository root. Frozen: relative to ``sys._MEIPASS``
    (``packaging/ecoa.spec`` copies ``ecoa/ui/assets`` to the same relative path).
    """
    base = Path(getattr(sys, "_MEIPASS", "") or Path(__file__).resolve().parents[2])
    return base.joinpath(*parts)


ASSETS_DIR = resource_path("ecoa", "ui", "assets")
QSS_PATH = Path(__file__).with_name("styles.qss")
_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")

DEFAULT_ACCENT = "#5B3FB8"   # uva: the brand purple (same as Eco's body)
ALT_ACCENT = "#35D07F"       # broto: the brand green
# Every swatch in Settings plus the extremes a free picker allows: the self-test runs them all.
TEST_ACCENTS = ("#5B3FB8", "#35D07F", "#FF6A55", "#FFC229", "#3AA8FF", "#FF5DB1",
                "#000000", "#FFFFFF", "#808080", "#FDE68A", "#1E3A8A")

def chevron_url(color_hex: str) -> str:
    """``url(...)`` of a chevron-down SVG in ``color_hex`` for QSS ``image:`` (combo arrows).

    QSS can only reference files, so one tiny SVG per colour is written to the cache folder
    (``<ECOA_HOME>/cache``). Returns ``none`` if it cannot be written.
    """
    try:
        from ecoa.infrastructure.paths import APP_DIR
        d = Path(APP_DIR) / "cache"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"chevron-{color_hex.lstrip('#').upper()}.svg"
        if not f.exists():
            f.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
                f'fill="none" stroke="{color_hex}" stroke-width="2.5" stroke-linecap="round" '
                'stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>', encoding="utf-8")
        return f'url("{f.as_posix()}")'
    except Exception:  # noqa: BLE001 - cosmetic only
        return "none"


# --------------------------------------------------------------------------- scales
# 8 pt grid: every spacing / size token is a multiple of 4 (half-step) or 8.
SPACING = {"xxs": 4, "xs": 8, "sm": 12, "md": 16, "lg": 24, "xl": 32}
RADII = {"xs": 6, "sm": 8, "md": 12, "lg": 16, "xl": 20, "xxl": 24}
TYPE_SCALE = {          # px; line-height ~1.4 for body, 1.2 for titles
    "caption": 11,
    "small": 12,
    "body": 14,
    "body_lg": 16,
    "title": 18,
    "display": 22,
}
MOTION = {              # ms; easing names map to QEasingCurve in components
    "instant": 90,      # pressed state
    "fast": 160,        # hover colour, toggles
    "base": 240,        # fades, slide-in of new text
    "slow": 400,        # waveform decay to flat, view switch
    "settle": 900,      # accent highlight easing back to normal text
    "breath": 2600,     # idle breathing period
}


# --------------------------------------------------------------------------- colour helpers
def hex_to_rgba(value: str, alpha: int = 255) -> RGBA:
    """'#22D3EE' / '22d3ee' / '#AARRGGBB' -> (r, g, b, a)."""
    s = value.strip().lstrip("#")
    if len(s) == 8:  # Qt style #AARRGGBB
        return int(s[2:4], 16), int(s[4:6], 16), int(s[6:8], 16), int(s[0:2], 16)
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        raise ValueError(f"not a hex colour: {value!r}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), alpha


def to_hex(c: RGBA | tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(c[0], c[1], c[2])


def mix(a: RGBA, b: RGBA, t: float) -> RGBA:
    """Linear blend a -> b by t (0..1), alpha included."""
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))  # type: ignore[return-value]


def with_alpha(c: RGBA, alpha: int) -> RGBA:
    return c[0], c[1], c[2], max(0, min(255, int(alpha)))


def composite(fg: RGBA, bg: RGBA) -> RGBA:
    """Alpha-composite fg over an opaque bg (what the eye actually sees)."""
    a = fg[3] / 255.0
    return (int(round(fg[0] * a + bg[0] * (1 - a))), int(round(fg[1] * a + bg[1] * (1 - a))),
            int(round(fg[2] * a + bg[2] * (1 - a))), 255)


def relative_luminance(c: RGBA | tuple[int, int, int]) -> float:
    """WCAG 2.x relative luminance of an sRGB colour."""
    def chan(v: int) -> float:
        x = v / 255.0
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * chan(c[0]) + 0.7152 * chan(c[1]) + 0.0722 * chan(c[2])


def contrast_ratio(fg: RGBA | tuple[int, int, int], bg: RGBA | tuple[int, int, int]) -> float:
    """WCAG contrast ratio (1..21). AA body text needs >= 4.5, large text / UI >= 3."""
    l1, l2 = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(fg: RGBA, bg: RGBA, target: float = 4.5) -> RGBA:
    """Darken/lighten ``fg`` towards black/white until it reaches ``target`` on ``bg``.

    Used for custom accents: a user may pick a pale yellow on the light theme, and
    text drawn in the accent colour must still pass WCAG AA.
    """
    if contrast_ratio(fg, bg) >= target:
        return fg
    toward = (0, 0, 0, 255) if relative_luminance(bg) > 0.4 else (255, 255, 255, 255)
    for step in range(1, 21):
        cand = mix(fg, toward, step / 20)
        if contrast_ratio(cand, bg) >= target:
            return with_alpha(cand, fg[3])
    return with_alpha(toward, fg[3])


def on_color(bg: RGBA) -> RGBA:
    """Black-ish or white text, whichever contrasts more with ``bg`` (for filled buttons)."""
    dark, light = (14, 11, 20, 255), (255, 255, 255, 255)   # INK
    return dark if contrast_ratio(dark, bg) >= contrast_ratio(light, bg) else light


LABEL_TARGET = 7.0    # text on an accent fill: AAA, the app is used by people with low vision


def accent_fill(c: RGBA, surface: RGBA, dark: bool) -> RGBA:
    """The user's colour as a fill for this theme, keeping its hue.

    1. The label on it (black-ish or white) must reach 7:1: move the fill away from the label.
    2. Dark theme: a fill that blends into the panel (< 3:1, e.g. black or the deep purple) turns
       light with a dark label, as Material 3 does for dark primaries.
    3. Light theme: a fill that is the panel's own colour (white, < 1.3:1) turns dark. Pale but
       visible fills (yellow, green) stay vivid: their darkened lip gives the 3:1 edge.
    """
    white, black = (255, 255, 255, 255), (0, 0, 0, 255)

    def lift(f: RGBA, label: RGBA, toward: RGBA) -> RGBA:
        for i in range(41):
            cand = mix(f, toward, i / 40)
            if contrast_ratio(label, cand) >= LABEL_TARGET:
                return cand
        return toward

    c = with_alpha(c, 255)
    if dark and contrast_ratio(c, surface) < 3.0:
        return lift(c, INK, white)
    if not dark and contrast_ratio(c, surface) < 1.3:
        return lift(c, white, black)
    label = on_color(c)
    return c if contrast_ratio(label, c) >= LABEL_TARGET else lift(c, label, black if label[0] > 128 else white)


def qss_color(c: RGBA) -> str:
    """QSS literal: '#RRGGBB' when opaque, else 'rgba(r, g, b, a)' (a 0..255, Qt syntax)."""
    return to_hex(c) if c[3] >= 255 else f"rgba({c[0]}, {c[1]}, {c[2]}, {c[3]})"


# --------------------------------------------------------------------------- palettes
# Base palettes. ``surface`` is the effective (opaque-equivalent) glass colour used
# for contrast maths; glass_top / glass_bottom are the translucent paint colours.
DARK: dict[str, RGBA] = {           # v3.2 "uva-noite": grape-black surfaces, no borders
    "bg": (8, 6, 14, 255),
    "surface": (19, 15, 30, 255),          # panel #130F1E
    "surface_alt": (34, 28, 50, 255),      # card #221C32
    "glass_top": (19, 15, 30, 250),        # top == bottom: panels paint flat
    "glass_bottom": (19, 15, 30, 250),
    "glass_border": (48, 40, 68, 255),     # menus/tooltips only; panels and cards have no outline
    "glass_highlight": (48, 40, 68, 255),
    "lip": (65, 60, 79, 255),               # 3-5 px bottom edge that gives cards/keys their relief; lighter than the card, as on Duolingo dark
    "text": (247, 245, 250, 255),
    "text_secondary": (180, 175, 192, 255),
    "text_muted": (143, 138, 156, 255),    # partial / provisional text
    "text_disabled": (92, 88, 104, 255),
    "success": (53, 208, 127, 255),        # broto: listening
    "warning": (255, 194, 41, 255),        # sol: processing
    "danger": (255, 106, 85, 255),         # coral: error
    "idle": (143, 138, 156, 255),
    "input_bg": (34, 28, 50, 255),
    "input_border": (48, 40, 68, 255),     # slider/switch track, never an outline
    "hover_bg": (255, 255, 255, 16),
    "pressed_bg": (0, 0, 0, 40),
    "scrollbar": (255, 255, 255, 46),
    "scrollbar_hover": (255, 255, 255, 90),
    "tooltip_bg": (34, 28, 50, 250),
    "menu_bg": (34, 28, 50, 250),
    "shadow": (0, 0, 0, 120),
    "key_bg": (247, 245, 250, 255),        # keycaps invert: light keys on the dark theme
    "key_text": (14, 11, 20, 255),
    "key_lip": (169, 163, 184, 255),
}

LIGHT: dict[str, RGBA] = {          # v3.2 "névoa": lilac-mist panel, white cards
    "bg": (230, 224, 242, 255),
    "surface": (244, 240, 251, 255),       # panel #F4F0FB
    "surface_alt": (255, 255, 255, 255),   # card #FFFFFF
    "glass_top": (244, 240, 251, 252),
    "glass_bottom": (244, 240, 251, 252),
    "glass_border": (230, 226, 238, 255),
    "glass_highlight": (230, 226, 238, 255),
    "lip": (194, 187, 209, 255),
    "text": (18, 16, 22, 255),
    "text_secondary": (78, 72, 92, 255),
    "text_muted": (106, 100, 120, 255),
    "text_disabled": (170, 165, 182, 255),
    "success": (22, 128, 72, 255),         # broto, darkened for AA as text
    "warning": (168, 98, 0, 255),
    "danger": (168, 42, 27, 255),          # AA on the ghost hover/pressed fills too
    "idle": (106, 100, 120, 255),
    "input_bg": (255, 255, 255, 255),
    "input_border": (220, 212, 238, 255),
    "hover_bg": (91, 63, 184, 14),
    "pressed_bg": (91, 63, 184, 26),
    "scrollbar": (18, 16, 22, 50),
    "scrollbar_hover": (18, 16, 22, 100),
    "tooltip_bg": (18, 16, 22, 240),
    "menu_bg": (255, 255, 255, 250),
    "shadow": (18, 16, 22, 50),
    "key_bg": (18, 16, 22, 255),           # keycaps invert: black keys on the light theme
    "key_text": (255, 255, 255, 255),
    "key_lip": (0, 0, 0, 255),
}

# Fixed role colours (v3.1): each role keeps its own hue and luminance in every theme, so a
# low-vision user never gets a same-colour screen. Text on all of them is INK.
INK: RGBA = (14, 11, 20, 255)
ROLE_COLORS: dict[str, RGBA] = {
    "primary": (53, 208, 127, 255),        # broto: Começar a ouvir, Salvar, Copiar, Tentar de novo
    "primary_lip": (31, 164, 99, 255),
    "live": (255, 194, 41, 255),           # sol: live dictation card, loading progress
    "live_lip": (217, 154, 0, 255),
    "state_ready": (53, 208, 127, 255),    # docked header status chip fills
    "state_loading": (255, 194, 41, 255),
    "state_error": (255, 106, 85, 255),
    "state_sleeping": (180, 155, 255, 255),
    "lang_pt": (180, 155, 255, 255),       # lilás
    "lang_en": (255, 194, 41, 255),        # sol
}
ON_ROLE_PAIRS = ("live", "state_ready", "state_loading", "state_error", "state_sleeping",
                 "lang_pt", "lang_en")

THEMES = ("dark", "light", "custom")


@dataclass
class Theme:
    """A resolved theme: base palette + accent + opacity -> colours and QSS tokens."""

    name: str = "dark"                 # "dark" | "light" | "custom" (custom = dark + picked accent)
    accent_hex: str = DEFAULT_ACCENT
    opacity: float = 0.92              # 0.4..1.0, scales glass alpha
    font_family: str = "Segoe UI"
    colors: dict[str, RGBA] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.opacity = max(0.4, min(1.0, float(self.opacity)))
        if self.name not in THEMES:
            self.name = "dark"
        if not self.accent_hex:
            self.accent_hex = DEFAULT_ACCENT
        self.colors = self._resolve()

    # ------------------------------------------------------------------ resolution
    @property
    def is_dark(self) -> bool:
        return self.name != "light"

    def _resolve(self) -> dict[str, RGBA]:
        base = dict(LIGHT if self.name == "light" else DARK)
        try:
            accent = hex_to_rgba(self.accent_hex or DEFAULT_ACCENT)
        except ValueError:
            log.warning("theme: invalid accent %r, using default", self.accent_hex)
            accent = hex_to_rgba(DEFAULT_ACCENT)
        surface = base["surface"]
        white, black = (255, 255, 255, 255), (0, 0, 0, 255)

        # Glass alpha follows the opacity slider (0.4..1.0) but never drops so low
        # that text loses its backdrop: alpha_min ~ 40 % of the authored value.
        for key in ("glass_top", "glass_bottom", "menu_bg", "tooltip_bg"):
            c = base[key]
            base[key] = with_alpha(c, int(c[3] * (0.35 + 0.65 * self.opacity)))

        accent = accent_fill(accent, surface, self.is_dark)
        base["accent"] = accent
        base["accent_hover"] = mix(accent, white if self.is_dark else black, 0.14)
        base["accent_soft"] = with_alpha(accent, 38)           # chips, selection, glow fill
        base["accent_soft_strong"] = with_alpha(accent, 72)
        base["accent_border"] = with_alpha(accent, 110)
        # Accent used *as text* must pass AA on the surface (cyan on white does not).
        # Checked on both the panel and the card: links ("Copiar") sit on cards.
        base["accent_text"] = ensure_contrast(ensure_contrast(accent, surface, 4.5), base["input_bg"], 4.5)
        base["on_accent"] = on_color(accent)
        base["selection_bg"] = accent                          # opaque, text on it is on_accent
        # v3 is flat: accent_2 is the accent itself, so every former accent gradient paints solid.
        base["accent_2"] = accent
        # Bottom edge of chunky accent fills. On the light theme it is what separates a pale fill
        # (yellow, green) from the panel, so it carries the 3:1 (WCAG 1.4.11 lets the edge do it).
        base["accent_lip"] = mix(accent, black, 0.28) if self.is_dark else ensure_contrast(
            mix(accent, black, 0.28), surface, 3.0)
        # A pressed chip/nav collapses its lip to 1 px: keep that pixel visible on the pressed face.
        base["accent_pressed"] = ensure_contrast(mix(accent, black, 0.18), base["accent_lip"], 1.3)
        base["tooltip_text"] = (241, 245, 249, 255)
        base.update(ROLE_COLORS)
        base["on_role"] = INK
        base["on_primary"] = INK
        base["primary_hover"] = mix(ROLE_COLORS["primary"], white, 0.14)
        # A green accent would merge selection into the green primary: darken the primary then.
        if contrast_ratio(accent, ROLE_COLORS["primary"]) < 1.3:
            base["primary"] = base["primary_hover"] = mix(ROLE_COLORS["primary"], black, 0.45)
            base["primary_lip"] = mix(ROLE_COLORS["primary_lip"], black, 0.45)
            base["on_primary"] = on_color(base["primary"])
        if not self.is_dark:        # the lip is the light primary's only 3:1 edge, as for accent_lip
            base["primary_lip"] = ensure_contrast(base["primary_lip"], surface, 3.0)
        # Opaque pressed face: the lip press paints the button's own alpha as its silhouette.
        pb = base["pressed_bg"]
        base["pressed_fill"] = mix(base["input_bg"], (pb[0], pb[1], pb[2], 255), pb[3] / 255)
        # A yellow accent would merge the focused card into the yellow live card: live goes lilac.
        if contrast_ratio(accent, ROLE_COLORS["live"]) < 1.3:
            base["live"], base["live_lip"] = ROLE_COLORS["lang_pt"], mix(ROLE_COLORS["lang_pt"], black, 0.28)
        return base

    # ------------------------------------------------------------------ accessors
    def rgba(self, name: str) -> RGBA:
        return self.colors[name]

    def tokens(self) -> dict[str, str]:
        """All ``{{token}}`` values for styles.qss."""
        t: dict[str, str] = {k: qss_color(v) for k, v in self.colors.items()}
        t["font_family"] = f'"{self.font_family}"'
        t["font_display"] = '"Bahnschrift"'                     # titles and labels; ships with Windows
        t["chevron_down"] = chevron_url(to_hex(self.rgba("text_secondary")))
        for k, v in TYPE_SCALE.items():
            t[f"fs_{k}"] = f"{v}px"
        for k, v in RADII.items():
            t[f"r_{k}"] = f"{v}px"
        for k, v in SPACING.items():
            t[f"sp_{k}"] = f"{v}px"
        return t

    def to_dict(self) -> dict[str, Any]:
        return {"theme": self.name, "accent": self.accent_hex, "opacity": self.opacity}


# --------------------------------------------------------------------------- QSS engine
def unreplaced_tokens(text: str) -> list[str]:
    """Names of ``{{token}}`` placeholders still present in ``text``."""
    return sorted(set(_TOKEN_RE.findall(text)))


def render_qss(template: str, tokens: dict[str, str]) -> str:
    """Substitute ``{{name}}`` placeholders. Unknown tokens are left in place and logged
    (they make Qt drop the rule, which is visible but never fatal)."""
    missing: set[str] = set()

    def repl(m: re.Match[str]) -> str:
        key = m.group(1)
        if key in tokens:
            return tokens[key]
        missing.add(key)
        return m.group(0)

    out = _TOKEN_RE.sub(repl, template)
    if missing:
        log.warning("theme: unknown QSS tokens: %s", ", ".join(sorted(missing)))
    return out


def load_template(path: Path = QSS_PATH) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        log.error("theme: cannot read %s: %s", path, exc)
        return ""


def build_stylesheet(theme: Theme, path: Path = QSS_PATH) -> str:
    return render_qss(load_template(path), theme.tokens())


# --------------------------------------------------------------------------- active theme
_current = Theme()
_listeners: list[Callable[[Theme], None]] = []


def current_theme() -> Theme:
    return _current


def subscribe(callback: Callable[[Theme], None]) -> Callable[[], None]:
    """Call ``callback(theme)`` after every theme change; returns an unsubscribe fn."""
    _listeners.append(callback)

    def unsubscribe() -> None:
        try:
            _listeners.remove(callback)
        except ValueError:
            pass

    return unsubscribe


def apply_theme(theme: Theme, app: Any | None = None) -> Theme:
    """Make ``theme`` current: render the QSS onto the QApplication and notify painters.

    Qt is imported lazily so this module stays importable without PyQt6.
    """
    global _current
    _current = theme
    if app is None:
        try:
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
        except ImportError:
            app = None
    if app is not None:
        try:
            app.setStyleSheet(build_stylesheet(theme))
        except Exception:  # noqa: BLE001 - a styling failure must never kill the UI
            log.exception("theme: failed to apply stylesheet")
    for cb in list(_listeners):
        try:
            cb(theme)
        except Exception:  # noqa: BLE001
            log.exception("theme: listener failed")
    return theme


# --------------------------------------------------------------------------- self-test
def _self_test() -> int:
    template = load_template()
    assert template, "styles.qss missing or empty"
    declared = set(unreplaced_tokens(template))
    print(f"styles.qss: {len(template.splitlines())} lines, {len(declared)} distinct tokens")
    variants = [Theme("dark"), Theme("dark", ALT_ACCENT), Theme("light"), Theme("light", ALT_ACCENT),
                Theme("custom", "#F59E0B", 0.5), Theme("custom", "#FDE68A", 1.0),
                *(Theme(n, a) for n in ("dark", "light") for a in TEST_ACCENTS)]
    for th in variants:
        css = render_qss(template, th.tokens())
        left = unreplaced_tokens(css)
        assert not left, f"{th.name}/{th.accent_hex}: unreplaced tokens {left}"
        assert css.count("{") == css.count("}"), "unbalanced braces in rendered QSS"
        surf = th.rgba("surface")
        checks = {
            "text": contrast_ratio(th.rgba("text"), surf),
            "text_secondary": contrast_ratio(th.rgba("text_secondary"), surf),
            "text_muted": contrast_ratio(th.rgba("text_muted"), surf),
            "accent_text": contrast_ratio(th.rgba("accent_text"), surf),
            "on_accent": contrast_ratio(th.rgba("on_accent"), th.rgba("accent")),
            "muted/card": contrast_ratio(th.rgba("text_muted"), th.rgba("input_bg")),
            "accent_text/card": contrast_ratio(th.rgba("accent_text"), th.rgba("input_bg")),
            "key_text": contrast_ratio(th.rgba("key_text"), th.rgba("key_bg")),
            "on_primary": contrast_ratio(th.rgba("on_primary"), th.rgba("primary")),
        }
        edge = th.rgba("accent") if th.is_dark else th.rgba("accent_lip")
        assert contrast_ratio(edge, th.rgba("surface")) >= 3.0, f"{th.name}/{th.accent_hex}: accent edge"
        assert contrast_ratio(th.rgba("accent_pressed"), th.rgba("accent_lip")) >= 1.3, \
            f"{th.name}/{th.accent_hex}: collapsed lip on the pressed face"
        assert checks["on_accent"] >= LABEL_TARGET, f"{th.name}/{th.accent_hex}: label on accent"
        checks.update({f"on_{k}": contrast_ratio(th.rgba("on_role"), th.rgba(k)) for k in ON_ROLE_PAIRS})
        for role in ("primary", "live"):   # the accent never paints the same as a role colour
            assert contrast_ratio(th.rgba("accent"), th.rgba(role)) >= 1.3 or th.rgba(role) != ROLE_COLORS[role], \
                f"{th.name}/{th.accent_hex}: accent merges with {role}"
        for k, v in checks.items():
            assert v >= 4.5, f"{th.name}/{th.accent_hex}: {k} contrast {v:.2f} < 4.5"
        print(f"  {th.name:<6} {th.accent_hex:<8} op={th.opacity:.2f}  OK  "
              + "  ".join(f"{k}={v:.2f}" for k, v in checks.items()))
    print("theme self-test passed: no unreplaced tokens, all text pairs >= WCAG AA 4.5:1")
    return 0


if __name__ == "__main__":
    raise SystemExit(_self_test())
