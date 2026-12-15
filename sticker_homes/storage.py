"""Image ingest and the content-addressed image store.

Every upload, whether a file or a URL, is decoded by Pillow and re-encoded as
a fresh PNG before anything is stored. Nothing the user sent is ever written
to disk or served back verbatim, so polyglot files, EXIF/GPS metadata, ICC
tricks and animated payloads all disappear. The stored file is named by the
sha256 of the re-encoded bytes, so identical images are stored once.

Layout: <data>/images/<sha[:2]>/<sha>.png      normalised RGBA, trimmed
                                 <sha>.webp     320 px thumbnail
"""

from __future__ import annotations

import hashlib
import io
import os
import threading
import time
import warnings
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

import httpx
from PIL import Image, ImageOps

from . import outbound
from .config import SITE_NAME, settings
from .pipeline import ALPHA_CUTOFF

ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP", "GIF"}
MAX_PIXELS = 64_000_000  # decoded size cap: decompression bombs die here (256 MB RGBA)
MAX_SIDE = 4000  # stored long side; ~280 mm at 360 dpi, more than A4 can use
MIN_SIDE = 16
THUMB_PX = 320
PREVIEW_PX = 900  # editor previews render from this, not the full image
FETCH_DEADLINE_SECONDS = 30.0  # all redirects together
MAX_REDIRECTS = 3

# Pillow only *warns* between MAX_IMAGE_PIXELS and 2x it; we turn the warning
# into an error below, so this is the real cap.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class UploadError(Exception):
    """User-facing reason an upload was refused."""


@dataclass(frozen=True)
class Normalised:
    png: bytes
    sha: str
    width: int
    height: int
    thumb: bytes = field(repr=False, compare=False)
    # Whitelisted PNG text chunks the uploader embedded (see EMBED_KEYS). Claims
    # only: the same trust level as the credit/licence fields of the edit form.
    meta: dict = field(default_factory=dict, compare=False)


# PNG text chunks we read before the re-encode drops them. Fixed keys, short
# values, never stored verbatim: services.embedded_fields cleans each one.
EMBED_KEYS = ("Title", "Author", "License", "Source", "Keywords")
EMBED_MAX = 400


def embedded_meta(im: Image.Image) -> dict[str, str]:
    if im.format != "PNG":
        return {}
    return {
        k: " ".join(v.split())[:EMBED_MAX]
        for k in EMBED_KEYS
        if isinstance(v := im.info.get(k), str) and v.strip()
    }


def max_bytes() -> int:
    return settings.max_upload_mb * 1024 * 1024


# Big decodes take a few hundred MB each; at most two at a time.
_decode_slots = threading.BoundedSemaphore(2)


def normalise(data: bytes) -> Normalised:
    """Decode, validate, flatten to one RGBA frame, trim, cap size, re-encode."""
    with _decode_slots:
        return _normalise(data)


def _decode(data: bytes) -> tuple[Image.Image, dict[str, str]]:
    """Decode an upload safely: size and pixel caps, allowed formats, first frame, RGBA."""
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > max_bytes():
        raise UploadError(f"Images can be at most {settings.max_upload_mb} MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            im = Image.open(io.BytesIO(data), formats=sorted(ALLOWED_FORMATS))
            if im.format not in ALLOWED_FORMATS:
                raise UploadError("Only PNG, JPEG, WebP and GIF images are accepted.")
            if im.width * im.height > MAX_PIXELS:
                raise UploadError("That image has too many pixels (64 MP max).")
            im.seek(0)  # first frame of animations
            im.load()  # text chunks after the image data are only read now
            meta = embedded_meta(im)
            im = ImageOps.exif_transpose(im)
            im = im.convert("RGBA")
    except UploadError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise UploadError("That image has too many pixels (64 MP max).") from exc
    except Exception as exc:  # noqa: BLE001 - any decoder failure is a bad upload
        raise UploadError("That file isn't a readable image.") from exc
    return im, meta


def _normalise(data: bytes) -> Normalised:
    im, meta = _decode(data)
    bbox = im.getchannel("A").point(lambda a: 255 if a >= ALPHA_CUTOFF else 0).getbbox()
    if not bbox:
        raise UploadError("That image is fully transparent.")
    im = im.crop(bbox)
    if max(im.size) > MAX_SIDE:
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    if min(im.size) < MIN_SIDE:
        raise UploadError(f"That image is too small ({im.width}x{im.height} px).")
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=6)  # no info dict passed: no metadata carried over
    png = buf.getvalue()
    sha = hashlib.sha256(png).hexdigest()
    return Normalised(png, sha, im.width, im.height, _thumbnail(im), meta)


PHOTO_MAX_SIDE = 2048  # photos sent to an image model; plenty for picking out one subject


def photo_for_model(data: bytes) -> tuple[bytes, str]:
    """A photo re-encoded for an image model: (bytes, mime type).

    Decoded with the same safety checks as `normalise`, so EXIF (GPS included) and
    every other byte the user sent are dropped. Shrunk to PHOTO_MAX_SIDE; JPEG unless
    it has transparency. Nothing is stored.
    """
    with _decode_slots:
        im, _ = _decode(data)
        if min(im.size) < MIN_SIDE:
            raise UploadError(f"That image is too small ({im.width}x{im.height} px).")
        im.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE), Image.LANCZOS)
        buf = io.BytesIO()
        if im.getchannel("A").getextrema()[0] < 255:
            im.save(buf, "PNG", compress_level=6)
            return buf.getvalue(), "image/png"
        im.convert("RGB").save(buf, "JPEG", quality=90)
        return buf.getvalue(), "image/jpeg"


def _thumbnail(im: Image.Image) -> bytes:
    small = im.copy()
    small.thumbnail((THUMB_PX, THUMB_PX), Image.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, "WEBP", quality=85, method=4)
    return buf.getvalue()


def image_path(sha: str) -> Path:
    return settings.image_dir / sha[:2] / f"{sha}.png"


def thumb_path(sha: str) -> Path:
    return settings.image_dir / sha[:2] / f"{sha}.webp"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}.{threading.get_ident()}")
    tmp.write_bytes(data)
    tmp.replace(path)


def store(img: Normalised) -> None:
    """Write the PNG and its thumbnail (no-op when this sha is already stored)."""
    if not image_path(img.sha).exists():
        _atomic_write(image_path(img.sha), img.png)
    if not thumb_path(img.sha).exists():
        _atomic_write(thumb_path(img.sha), img.thumb)


def remove(sha: str) -> None:
    for p in (image_path(sha), thumb_path(sha)):
        p.unlink(missing_ok=True)


def disk_has_room() -> bool:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    free = os_free_bytes(settings.data_dir)
    return free >= settings.min_free_gb * 1024**3


def os_free_bytes(path: Path) -> int:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


# ---------------------------------------------------------------- preview cache

_previews: OrderedDict[str, Image.Image] = OrderedDict()
_previews_lock = threading.Lock()


def preview_source(sha: str) -> Image.Image:
    """The stored image shrunk to preview scale, kept in a small LRU: decoding a
    4000 px PNG on every slider move would take a second each time."""
    with _previews_lock:
        if sha in _previews:
            _previews.move_to_end(sha)
            return _previews[sha].copy()
    im = Image.open(image_path(sha)).convert("RGBA")
    im.thumbnail((PREVIEW_PX, PREVIEW_PX), Image.LANCZOS)
    with _previews_lock:
        _previews[sha] = im
        while len(_previews) > 64:
            _previews.popitem(last=False)
    return im.copy()


# ---------------------------------------------------------------- URL fetch
#
# Server-side fetches are the classic SSRF hole, so: http(s) only, default
# ports only, every resolved address must be globally routable (no loopback,
# RFC 1918, link-local, CGNAT/Tailscale 100.64/10, ULA...), and the request
# goes to the exact IP we checked (Host header + TLS SNI keep the name), which
# closes the DNS-rebinding gap between "check" and "connect". Redirects are
# followed by hand so every hop is checked the same way. outbound.request cuts
# the body off at the upload limit and the whole fetch at a deadline. On stork
# the container's egress firewall also blocks the tailnet/LAN; this is the in-app layer.


def _public_ip(host: str, port: int) -> str:
    try:
        return outbound.public_ip(host, port)
    except outbound.OutboundError as exc:
        raise UploadError(str(exc)) from exc


def fetch_url(url: str) -> tuple[bytes, str]:
    """Download an image from a public URL. Returns (bytes, final url)."""
    url = url.strip()
    if len(url) > 2048:
        raise UploadError("That URL is too long.")
    limit = max_bytes()
    give_up_at = time.monotonic() + FETCH_DEADLINE_SECONDS
    for _ in range(MAX_REDIRECTS + 1):
        try:
            u = httpx.URL(url)
        except Exception as exc:  # noqa: BLE001
            raise UploadError("That doesn't look like a URL.") from exc
        if u.scheme not in ("http", "https") or not u.raw_host:
            raise UploadError("Only http(s) URLs can be fetched.")
        if u.port not in (None, 80, 443):
            raise UploadError("Only URLs on the standard ports can be fetched.")
        if u.userinfo:
            raise UploadError("URLs with credentials aren't accepted.")
        port = u.port or (443 if u.scheme == "https" else 80)
        host = outbound.ascii_host(u)
        ip = _public_ip(host, port)
        target = u.copy_with(host=ip)
        headers = {
            "Host": u.netloc.decode("ascii"),
            "User-Agent": f"{SITE_NAME}/{settings.version} (image import)",
            "Accept": "image/png,image/webp,image/jpeg,image/gif;q=0.9,*/*;q=0.1",
        }
        remaining = give_up_at - time.monotonic()
        if remaining <= 0:
            raise UploadError("Couldn't download that URL (it took too long).")
        try:
            reply = outbound.request(
                "GET",
                target,
                headers=headers,
                extensions={"sni_hostname": host},
                max_bytes=limit,
                deadline=remaining,
            )
        except outbound.TooLarge as exc:
            raise UploadError(f"Images can be at most {settings.max_upload_mb} MB.") from exc
        except httpx.HTTPError as exc:
            raise UploadError(f"Couldn't download that URL ({type(exc).__name__}).") from exc
        if 300 <= reply.status < 400:
            loc = reply.headers.get("location", "")
            if not loc:
                raise UploadError("The URL redirected nowhere.")
            url = urljoin(str(u), loc)
            continue
        if reply.status != 200:
            raise UploadError(f"The server answered {reply.status}.")
        return reply.body, str(u)
    raise UploadError("Too many redirects.")


def name_from(filename_or_url: str) -> str:
    """A readable default sticker name from a file name or URL path."""
    base = filename_or_url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    base = base.rsplit(".", 1)[0] if "." in base else base
    base = "".join(c if c.isalnum() or c in "-_ " else " " for c in base)
    base = " ".join(base.replace("_", " ").split())
    return (base or "sticker")[:60]
