"""Share image of cloudhil.tech (1200x630), drawn with the fonts and colours of the site.

Usage: python3 bin/make-og.py src/cloudhil/static/og.png
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).resolve().parent.parent / "src" / "cloudhil" / "static" / "fonts"
S = 2  # supersampling
W, H = 1200 * S, 630 * S
BG, SURFACE, HAIR = (233, 235, 230), (244, 245, 241), (208, 211, 205)
INK, INK2 = (13, 16, 14), (60, 67, 62)
ACCENT, CODE = (255, 79, 18), (200, 247, 212)

BOARDS = (
    ("STM32N657", "Cortex-M55"),
    ("STM32H735", "Cortex-M7"),
    ("STM32F429", "Cortex-M4"),
    ("LPC55S69", "Cortex-M33"),
)


def sans(size, weight):
    f = ImageFont.truetype(str(FONTS / "plex-sans-var.woff2"), int(size * S))
    axes = [a["default"] for a in f.get_variation_axes()]
    for i, a in enumerate(f.get_variation_axes()):
        if a["minimum"] <= weight <= a["maximum"] and a["maximum"] > 200:
            axes[i] = weight
    f.set_variation_by_axes(axes)
    return f


def mono(size, weight):
    return ImageFont.truetype(str(FONTS / f"plex-mono-{weight}.woff2"), int(size * S))


def main(out):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    for x in range(0, W, 32 * S):
        d.line((x, 0, x, H), fill=HAIR, width=S)
    for y in range(0, H, 32 * S):
        d.line((0, y, W, y), fill=HAIR, width=S)

    # brand, as in the header of the site
    d.rectangle((72 * S, 66 * S, 92 * S, 86 * S), fill=ACCENT, outline=INK, width=S)
    x, f = 106 * S, mono(24, 600)
    for c in "CLOUDHIL":
        d.text((x, 60 * S), c, font=f, fill=INK)
        x += f.getlength(c) + 1.4 * S

    # headline
    f = sans(61, 700)
    for i, line in enumerate(("Your agent codes", "in minutes.", "Don’t wait days", "for the board.")):
        d.text((72 * S, (128 + i * 72) * S), line, font=f, fill=INK if i < 2 else ACCENT)

    # the four boards
    left, top, right, row = 706 * S, 146 * S, 1122 * S, 66 * S
    bottom = top + row * len(BOARDS)
    d.rectangle((left + 8 * S, top + 8 * S, right + 8 * S, bottom + 8 * S), fill=INK)
    d.rectangle((left, top, right, bottom), fill=SURFACE, outline=INK, width=2 * S)
    f_chip, f_core = mono(23, 600), mono(19, 400)
    for i, (chip, core) in enumerate(BOARDS):
        y = top + i * row
        if i:
            d.line((left, y, right, y), fill=INK, width=S)
        d.text((left + 24 * S, y + 17 * S), chip, font=f_chip, fill=INK)
        d.text((right - 24 * S - f_core.getlength(core), y + 20 * S), core, font=f_core, fill=INK2)

    # bottom bar
    f = mono(21, 500)
    # The mono font of the site has no arrow: "->" is drawn.
    parts = (("send the ELF", CODE), ("->", CODE), ("real board", ACCENT), ("->", CODE),
             ("serial output in under a minute", CODE))
    arrow = 50 * S
    width = sum(arrow if t == "->" else f.getlength(t) for t, _ in parts)
    x0, y0, y1 = 72 * S, 500 * S, 562 * S
    x1 = x0 + width + 48 * S
    d.rectangle((x0 + 8 * S, y0 + 8 * S, x1 + 8 * S, y1 + 8 * S), fill=ACCENT)
    d.rectangle((x0, y0, x1, y1), fill=INK)
    x = x0 + 24 * S
    for text, colour in parts:
        if text == "->":
            a, b, y = x + 13 * S, x + arrow - 13 * S, y0 + 31 * S
            d.line((a, y, b, y), fill=colour, width=2 * S)
            d.line((b - 7 * S, y - 7 * S, b, y, b - 7 * S, y + 7 * S), fill=colour, width=2 * S, joint="curve")
            x += arrow
            continue
        d.text((x, y0 + 16 * S), text, font=f, fill=colour)
        x += f.getlength(text)
    f = mono(24, 600)
    d.text((1130 * S - f.getlength("cloudhil.tech"), y0 + 14 * S), "cloudhil.tech", font=f, fill=INK)

    img.resize((1200, 630), Image.LANCZOS).save(out, "PNG", optimize=True)


if __name__ == "__main__":
    main(sys.argv[1])
