"""
Generate the installer artwork from the brand icon (build-time only, needs Pillow).

Outputs into ``packaging/assets/``:

* ``ecoa.ico``                      16-256 px, used by the exe, shortcuts and the installer
* ``wizard-large.bmp`` / ``-2x``    Inno Setup welcome/finish side image (164x314, 328x628)
* ``wizard-small.bmp`` / ``-2x``    Inno Setup top-right page icon (55x55, 110x110)

Palette: dark #0B1020 background, cyan #22D3EE -> purple #A855F7 accent (design/brand).
Run:  python packaging/make_icons.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ICON_SRC = ROOT / "design" / "brand" / "ecoa-icon-v2-1024.png"
OUT = Path(__file__).resolve().parent / "assets"

BG = (11, 16, 32)            # #0B1020
CYAN = (34, 211, 238)        # #22D3EE
PURPLE = (168, 85, 247)      # #A855F7
TEXT = (238, 242, 255)
MUTED = (140, 150, 180)

ICO_SIZES = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
FONT_CANDIDATES = ("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")
FONT_LIGHT = ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf")


def _font(candidates: tuple[str, ...], size: int) -> ImageFont.ImageFont:
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _gradient(size: tuple[int, int], c0, c1) -> Image.Image:
    """Diagonal linear gradient c0 (top-left) -> c1 (bottom-right)."""
    w, h = size
    ramp = Image.linear_gradient("L").resize((w, h))          # vertical 0..255
    horiz = Image.linear_gradient("L").rotate(90).resize((w, h))
    mix = Image.blend(ramp, horiz, 0.5)
    return Image.composite(Image.new("RGB", size, c1), Image.new("RGB", size, c0), mix)


def _background(size: tuple[int, int]) -> Image.Image:
    """Dark base with two soft colour glows (cyan top-left, purple bottom-right)."""
    w, h = size
    img = Image.new("RGB", size, BG)
    glow = Image.new("RGB", size, BG)
    d = ImageDraw.Draw(glow)
    r = int(max(w, h) * 0.55)
    d.ellipse((-r // 2, -r // 2, r, r), fill=CYAN)
    d.ellipse((w - r, h - r, w + r // 2, h + r // 2), fill=PURPLE)
    glow = glow.filter(ImageFilter.GaussianBlur(max(w, h) * 0.22))
    return Image.blend(img, glow, 0.20)                          # subtle, not a rainbow


def _icon(px: int) -> Image.Image:
    return Image.open(ICON_SRC).convert("RGBA").resize((px, px), Image.LANCZOS)


def _paste_icon(base: Image.Image, icon: Image.Image, xy: tuple[int, int]) -> None:
    """Paste with a faint cyan->purple halo behind the icon."""
    halo = Image.new("RGBA", base.size, (0, 0, 0, 0))
    g = _gradient(icon.size, CYAN, PURPLE).convert("RGBA")
    g.putalpha(icon.getchannel("A").point(lambda a: a * 110 // 255))   # follow the rounded shape
    halo.paste(g, xy)
    halo = halo.filter(ImageFilter.GaussianBlur(icon.width * 0.18))
    base.paste(halo, (0, 0), halo)
    base.paste(icon, xy, icon)


def wizard_large(scale: int) -> Image.Image:
    w, h = 164 * scale, 314 * scale
    img = _background((w, h))
    # a thin accent line down the right edge separates the art from the page
    edge = _gradient((max(2, scale * 2), h), CYAN, PURPLE)
    img.paste(edge, (w - edge.width, 0))
    ic = 96 * scale
    _paste_icon(img, _icon(ic), ((w - ic) // 2, 58 * scale))
    d = ImageDraw.Draw(img)
    word_font = _font(FONT_CANDIDATES, 38 * scale)
    d.text((w // 2, 190 * scale), "Ecoa", font=word_font, fill=TEXT, anchor="mm")
    tag = _font(FONT_LIGHT, 11 * scale)
    d.text((w // 2, 224 * scale), "Sua voz, em texto.", font=tag, fill=MUTED, anchor="mm")
    d.text((w // 2, 240 * scale), "Em tempo real. No seu PC.", font=tag, fill=MUTED, anchor="mm")
    return img


def wizard_small(scale: int) -> Image.Image:
    s = 55 * scale
    img = _background((s, s))
    ic = 38 * scale
    _paste_icon(img, _icon(ic), ((s - ic) // 2, (s - ic) // 2))
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    _icon(512).save(OUT / "ecoa.ico", format="ICO", sizes=ICO_SIZES)
    for suffix, scale in (("", 1), ("-2x", 2)):
        wizard_large(scale).save(OUT / f"wizard-large{suffix}.bmp", format="BMP")
        wizard_small(scale).save(OUT / f"wizard-small{suffix}.bmp", format="BMP")
    for f in sorted(OUT.iterdir()):
        print(f"  {f.relative_to(ROOT)}  {f.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
