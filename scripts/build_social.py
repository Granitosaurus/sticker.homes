"""Build the site's own social cards and raster icons (committed, so nothing runs at deploy).

    uv run python scripts/build_social.py

Writes static/social/{site,guide}.jpg, static/icon-{192,512}.png, static/apple-touch-icon.png
and static/favicon.ico. The art is the favicon, the site's own printer drawing and CC0 busts
from the Build sets (static/generators/NOTICE.md). Bump SITE_CARD/GUIDE_CARD's ?v= in web.py
after changing a card, or link previews keep the old one.
"""

from __future__ import annotations

import io
import random
import re
from pathlib import Path

import resvg_py
from build_check import random_selection
from PIL import Image

from sticker_homes import cards, generators

ROOT = Path(__file__).parent.parent / "sticker_homes"
STATIC = ROOT / "static"
INK = "#23263a"


def svg(markup: str, width: int) -> Image.Image:
    raw = bytes(resvg_py.svg_to_bytes(svg_string=markup, width=width))
    im = Image.open(io.BytesIO(raw)).convert("RGBA")
    return im.crop(im.getchannel("A").getbbox())


def shape(path: str, fill: str) -> Image.Image:
    return svg(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><path fill="{fill}" '
        f'stroke="{INK}" stroke-width="4" stroke-linejoin="round" d="{path}"/></svg>',
        500,
    )


def icons() -> None:
    logo = (STATIC / "favicon.svg").read_text()

    def png(size: int) -> Image.Image:
        raw = bytes(resvg_py.svg_to_bytes(svg_string=logo, width=size))
        return Image.open(io.BytesIO(raw)).convert("RGBA")

    for size in (192, 512):
        png(size).save(STATIC / f"icon-{size}.png", optimize=True)
    png(256).save(STATIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    # iOS paints transparency black and rounds the corners itself.
    touch = Image.new("RGB", (180, 180), "#fefaf1")
    art = png(140)
    touch.paste(art, (20, 20), art)
    touch.save(STATIC / "apple-touch-icon.png", optimize=True)


def bust(gen_id: str, seed: int, skin: str) -> Image.Image:
    gen = generators.get(gen_id)
    data = random_selection(gen, random.Random(seed))
    data["mirror"] = False
    data["colors"]["body"] = skin
    raw = generators.render_png(gen, generators.clean_selection(gen, data))
    im = Image.open(io.BytesIO(raw)).convert("RGBA")
    im = im.crop(im.getchannel("A").getbbox())
    im.thumbnail((700, 700), Image.LANCZOS)
    return im


STAR = "M50 6l12 26 28 4-20 20 5 28-25-13-25 13 5-28L10 36l28-4z"
HEART = "M50 88C10 58 6 42 10 28 18 8 42 10 50 28 58 10 82 8 90 28 94 42 90 58 50 88z"


def social() -> None:
    out = STATIC / "social"
    out.mkdir(exist_ok=True)
    # The printer is the drawing on the front page's guide panel.
    index = (ROOT / "templates" / "index.html.jinja").read_text()
    printer = re.search(r'<svg class="w-32 flex-none".*?</svg>', index, re.S)[0]
    printer = printer.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    home = svg((STATIC / "favicon.svg").read_text(), 500)
    site = [
        bust("openpeeps", 4, "#B87B54"),  # seeds picked by eye
        shape(STAR, "#f7c948"),
        bust("openpeeps", 19, "#F2C9A5"),
        home,
    ]
    guide = [shape(HEART, "#e8553e"), svg(printer, 700), shape(STAR, "#f7c948")]
    for name, art, title, subtitle in (
        ("site", site, "Every sticker needs a home", "make sticker sheets to print and cut"),
        ("guide", guide, "How to print stickers", "an animated guide to making them at home"),
    ):
        (out / f"{name}.jpg").write_bytes(cards.jpeg(cards.draw(art, title, subtitle, "site")))


if __name__ == "__main__":
    icons()
    social()
