"""Download a Kitbitz kit's PNGs and embed credit/licence metadata in each.

    uv run python scripts/fetch_kitbitz.py winter-kit ~/Pictures/kitbitz/winter-kit

Kitbitz (https://kitbitz.art) publishes every illustration as CC0 and lists them
in https://kitbitz.art/catalog.v1.json (the site is a SPA, so there is nothing to
scrape from the HTML). Each PNG gets the text chunks that storage.EMBED_KEYS reads
on upload (Title, Author, License, Source, Keywords), so uploading it to
sticker.homes fills in the name, credit, licence, source and tags by itself.
Description/Copyright/Comment are extra, for other viewers (exiftool, GIMP...).
Pixel data is written back untouched. Existing files are skipped.
"""

from __future__ import annotations

import io
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import unquote, urlparse

from PIL import Image
from PIL.PngImagePlugin import PngInfo

CATALOG = "https://kitbitz.art/catalog.v1.json"
CREDIT = "Kitbitz"
UA = "sticker.homes kit import (+https://sticker.homes)"


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def main(kit: str, out: Path) -> None:
    catalog = json.loads(get(CATALOG))
    lic = catalog["license"]
    assets = [a for a in catalog["assets"] if a["kit"] == kit]
    if not assets:
        sys.exit(f"no assets for kit {kit!r}")
    kit_url = f"https://kitbitz.art/kits/{kit}"
    out.mkdir(parents=True, exist_ok=True)
    for i, a in enumerate(assets, 1):
        url = a["formats"]["png1x"]
        dest = out / unquote(Path(urlparse(url).path).name)
        if dest.exists():
            continue
        im = Image.open(io.BytesIO(get(url)))
        im.load()
        assert im.format == "PNG", url
        tags = dict.fromkeys(["kitbitz", kit.removesuffix("-kit"), slug(a["category"]), *a["tags"]])
        info = PngInfo()
        for k, v in {
            "Title": a["name"],
            "Author": CREDIT,
            "License": lic["url"],
            "Source": a["detailUrl"],
            "Keywords": " ".join(tags),
            "Description": a["description"],
            "Copyright": f"{lic['name']} ({lic['id']}), {CREDIT}",
            "Comment": f"From the {kit} kit, {kit_url}",
        }.items():
            info.add_text(k, v)
        im.save(dest, "PNG", pnginfo=info, optimize=True)
        print(f"{i:>3}/{len(assets)} {dest.name}  {im.width}x{im.height}")
        time.sleep(0.2)  # be polite
    print(f"done: {len(assets)} assets in {out}")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]).expanduser())
