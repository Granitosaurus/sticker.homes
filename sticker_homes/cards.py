"""Social cards: the 1200x630 picture a shared link unfolds into.

A home's card shows its first stickers on the home's own theme; a library sticker's card
shows that sticker. They are drawn on request from the stored thumbnails and kept in a small
in-memory cache. The site's own cards (front page, guide) are drawn with the same code by
scripts/build_social.py and committed under static/social/.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
from collections import OrderedDict
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import storage
from .config import SITE_NAME

FONT = Path(__file__).parent / "fonts" / "Nunito.ttf"  # covers Latin, Cyrillic, Vietnamese
ICON = Path(__file__).parent / "static" / "icon-192.png"
SIZE = (1200, 630)
MAX_STICKERS = 10
DESIGN = 1  # bump when the drawing changes, so link previews fetch the new look
# Cards aren't in the CDN purge queue (cdn.py), so a takedown reaches them by expiry: keep it short.
CACHE_CONTROL = "public, max-age=300, s-maxage=300"

# (roof, wall, ink, plate): the .home-theme-* colours of assets/app.css as sRGB.
THEMES = {
    "meadow": ("#409d48", "#f6f5db", "#14361d", "#ffffff"),
    "candy": ("#f080b8", "#ffe9f5", "#6e204b", "#ffffff"),
    "midnight": ("#4a4b96", "#192241", "#efe4c7", "#202b51"),
    "kraft": ("#66442c", "#c8a47a", "#2d1d14", "#eee4cf"),
    "ocean": ("#007bad", "#caf0f5", "#003151", "#ffffff"),
    "sunset": ("#a5397e", "#ffcca2", "#52151a", "#ffffff"),
    "arcade": ("#e068d8", "#110f1e", "#98f283", "#1b1630"),
    "notebook": ("#4081d2", "#fdfcf8", "#203351", "#ffffff"),
    "site": ("#e85339", "#f7efe0", "#23263a", "#ffffff"),
}
TILT = (-4, 3, -2, 5, -3, 2)
STAGE = (50, 84, 1150, 440)  # where the stickers go: left, top, right, bottom

_cache: OrderedDict[str, bytes] = OrderedDict()
_cache_lock = threading.Lock()
_slots = threading.BoundedSemaphore(2)  # CPU guard, like render.py's previews


def version(title: str, subtitle: str, theme: str, shas: list[str]) -> str:
    """Changes whenever the card would look different; goes in its URL as ?v=."""
    raw = json.dumps([DESIGN, title, subtitle, theme, shas])
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def home_args(home: dict, covers: list[dict]) -> tuple[str, str, str, list[str]]:
    shas = [c["image_sha"] for c in covers[:MAX_STICKERS]]
    return home["title"], f"a sticker home by @{home['owner_acct']}", home["theme"], shas


def sticker_args(sticker: dict) -> tuple[str, str, str, list[str]]:
    credit = f"by {sticker['credit']}" if sticker["credit"] else "a sticker from the library"
    return sticker["name"], credit, "site", [sticker["image_sha"]]


def render(title: str, subtitle: str, theme: str, shas: list[str]) -> bytes:
    """The card as JPEG bytes, from the cache if it was drawn before."""
    key = version(title, subtitle, theme, shas)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    with _slots:
        images = []
        for sha in shas:
            try:
                with Image.open(storage.thumb_path(sha)) as im:
                    images.append(im.convert("RGBA"))
            except OSError:
                continue
        data = jpeg(draw(images, title, subtitle, theme))
    with _cache_lock:
        _cache[key] = data
        while len(_cache) > 100:
            _cache.popitem(last=False)
    return data


def jpeg(card: Image.Image) -> bytes:
    # JPEG, not PNG: WhatsApp drops preview images over a few hundred KB.
    out = io.BytesIO()
    card.save(out, "JPEG", quality=88, optimize=True, progressive=True)
    return out.getvalue()


# ------------------------------------------------------------------------- drawing


def draw(stickers: list[Image.Image], title: str, subtitle: str, theme: str) -> Image.Image:
    roof, wall, ink, plate = THEMES.get(theme, THEMES["site"])
    # Shapes are drawn at twice the size and scaled down, which smooths their edges.
    big = Image.new("RGB", (SIZE[0] * 2, SIZE[1] * 2), wall)
    d = ImageDraw.Draw(big)
    dot = Image.blend(Image.new("RGB", (1, 1), wall), Image.new("RGB", (1, 1), ink), 0.16)
    for y in range(30, big.height, 44):
        for x in range(22, big.width, 44):
            d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=dot.getpixel((0, 0)))
    for x in range(0, big.width, 120):  # a row of roof tiles
        d.ellipse((x, 24, x + 120, 116), fill=roof, outline=ink, width=8)
    d.rectangle((0, 0, big.width, 70), fill=roof)
    box = (80, 916, 2320, 1204)
    d.rounded_rectangle([v + 12 for v in box], 44, fill=ink)
    d.rounded_rectangle(box, 44, fill=plate, outline=ink, width=8)
    card = big.resize(SIZE, Image.LANCZOS)

    for im, (x, y, w, h), angle in _arrange(stickers):
        _stick(card, im, x, y, w, h, angle)
    _label(card, title, subtitle, ink)
    return card


def _arrange(stickers: list[Image.Image]) -> list:
    """Rows of equally tall stickers, in the split that fills the stage best."""
    left, top, right, bottom = STAGE
    width, height, gap = right - left, bottom - top, 24
    ratios = [im.width / im.height for im in stickers]
    best, best_score = [], 0.0
    for rows in (1, 2):
        for n in range(rows, len(stickers) + 1):
            first = (n + 1) // 2 if rows == 2 else n
            spans = [range(0, first), range(first, n)][:rows]
            tall = (height - gap * (rows - 1)) / rows
            layout, area = [], 0.0
            for span in spans:
                total = sum(ratios[i] for i in span)
                h = min(tall, (width - gap * (len(span) - 1)) / total)
                layout.append((span, h))
                area += h * h * total
            score = area * n**0.35  # bigger is better, but show some variety
            if score > best_score:
                best, best_score = layout, score
    out = []
    y = top + (height - sum(h for _, h in best) - gap * (len(best) - 1)) / 2
    for span, h in best:
        row = sum(ratios[i] * h for i in span)
        # share out some of the spare width, so a few stickers don't huddle in the middle
        space = gap + min(60, (width - row - gap * (len(span) - 1)) / (len(span) + 1))
        x = left + (width - row - space * (len(span) - 1)) / 2
        for i in span:
            w = ratios[i] * h
            out.append((stickers[i], (x, y, w, h), TILT[i % len(TILT)]))
            x += w + space
        y += h + gap
    return out


def _stick(
    card: Image.Image, im: Image.Image, x: float, y: float, w: float, h: float, angle: int
) -> None:
    """Paste a sticker with a white die-cut edge and a soft shadow."""
    pad = 24
    im = im.resize((max(1, round(w * 0.95)), max(1, round(h * 0.95))), Image.LANCZOS)
    art = Image.new("RGBA", (im.width + pad * 2, im.height + pad * 2))
    art.paste(im, (pad, pad))
    art = art.rotate(angle, Image.BICUBIC, expand=True)
    alpha = art.getchannel("A")
    edge = alpha.filter(ImageFilter.GaussianBlur(3.5)).point(lambda a: min(255, max(0, a - 12) * 9))
    edge = ImageChops.lighter(edge, alpha)
    at = (round(x + (w - art.width) / 2), round(y + (h - art.height) / 2))
    shadow = edge.filter(ImageFilter.GaussianBlur(5)).point(lambda a: a * 3 // 10)
    card.paste("#000000", (at[0], at[1] + 6), shadow)
    card.paste("#ffffff", at, edge)
    card.paste(art, at, art)


def _font(size: int, weight: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(FONT, size)
    font.set_variation_by_axes([weight])
    return font


def printable(text: str, fallback: str) -> str:
    """`text` without the characters the font lacks (emoji), or `fallback` when what's left
    wouldn't stand for it (a title in Thai or Japanese)."""
    font = _font(40, 900)

    def picture(ch: str) -> tuple:
        mask = font.getmask(ch)
        return mask.size, bytes(mask)

    missing = picture("\U0010ffff")
    kept = "".join(c for c in text if c.isspace() or picture(c) != missing)
    kept = " ".join(kept.split())
    letters = sum(c.isalnum() for c in text)
    return kept if letters and sum(c.isalnum() for c in kept) * 2 > letters else fallback


def _fit(text: str, width: int, size: int, least: int, weight: int) -> tuple:
    """The largest font from `size` down to `least` that fits; past that, cut the text."""
    font = _font(size, weight)
    while font.getlength(text) > width and size > least:
        size -= 2
        font = _font(size, weight)
    if font.getlength(text) > width:
        while text and font.getlength(text + "…") > width:
            text = text[:-1]
        text = text.rstrip() + "…"
    return text, font


def _label(card: Image.Image, title: str, subtitle: str, ink: str) -> None:
    d = ImageDraw.Draw(card)
    name = _font(34, 900)
    brand = 64 + 12 + round(name.getlength(SITE_NAME))
    x = 1160 - 32 - brand
    with Image.open(ICON) as raw:
        icon = raw.convert("RGBA").resize((64, 64), Image.LANCZOS)
    card.paste(icon, (x, 498), icon)
    d.text((x + 76, 530), SITE_NAME, font=name, fill=ink, anchor="lm")
    width = x - 32 - 76
    text, font = _fit(printable(title, "A sticker home"), width, 64, 40, 900)
    d.text((76, 508), text, font=font, fill=ink, anchor="lm")
    text, font = _fit(printable(subtitle, SITE_NAME), width, 30, 24, 700)
    d.text((76, 566), text, font=font, fill=ink, anchor="lm")
