"""Cloudflare edge cache for /img/: cache headers and purging images that stop being public.

The whole site already reaches the internet through a Cloudflare Tunnel, so Cloudflare
sits in front of every request. Public images may be kept at the edge for
`settings.image_edge_ttl` seconds; private ones never (`private`), and neither are 404s
(`no-store`): whether an image exists depends on who asks.

Purging is optional (HOMES_CDN_ZONE_ID + HOMES_CDN_API_TOKEN). Triggers in db.SCHEMA_POST
queue every image whose visibility may have dropped; `flush` (run by the app's background
loop) re-checks them and purges the URLs of those no longer public. Without purge settings
the queue is just emptied, and the edge TTL is capped at the browser's hour, so a takedown
still reaches every cache within an hour.
"""

from __future__ import annotations

import json
import logging
import re
import time

import httpx

from . import db, outbound, services
from .config import IMAGE_MAX_AGE, settings

log = logging.getLogger("sticker_homes")

PURGE_API = "https://api.cloudflare.com/client/v4/zones/{zone}/purge_cache"
PURGE_BATCH = 30  # URLs per purge request (the smallest per-request cap across plans)
FLUSH_LIMIT = 500  # queue rows read per flush
RETRY_SECONDS = 60
_retry_at = 0.0


def image_cache_control(public: bool) -> str:
    """A private image must not sit in a shared cache. Public ones: an hour in browsers,
    `image_edge_ttl` at the edge (an hour too unless takedowns are purged)."""
    if not public:
        return f"private, max-age={IMAGE_MAX_AGE}"
    return f"public, max-age={IMAGE_MAX_AGE}, s-maxage={settings.image_edge_ttl}"


def download_name(raw: str) -> str:
    """A safe file name (ascii letters, digits, dashes) for Content-Disposition."""
    s = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return s[:60].strip("-") or "sticker"


def image_urls(sha: str) -> list[str]:
    return [settings.url(f"/img/{sha}.png"), settings.url(f"/img/{sha}.webp")]


def purge_urls(urls: list[str]) -> None:
    """Ask Cloudflare to drop these URLs from its cache. Raises on any failure."""
    for i in range(0, len(urls), PURGE_BATCH):
        reply = outbound.request(
            "POST",
            PURGE_API.format(zone=settings.cdn_zone_id),
            max_bytes=64 * 1024,
            deadline=20,
            headers={"Authorization": f"Bearer {settings.cdn_api_token}"},
            json={"files": urls[i : i + PURGE_BATCH]},
        )
        try:
            ok = reply.status == 200 and json.loads(reply.body).get("success") is True
        except ValueError:
            ok = False
        if not ok:
            raise outbound.OutboundError(f"Cloudflare purge failed (HTTP {reply.status})")


def flush() -> int:
    """Purge queued images that are no longer public. Returns how many images were purged.

    No network inside a transaction: read the queue, purge, then delete only the rows
    that were read (anything queued meanwhile waits for the next flush).
    """
    global _retry_at
    if time.monotonic() < _retry_at:
        return 0
    with db.read() as conn:
        rows = conn.execute(
            "SELECT id, sha FROM cdn_purge ORDER BY id LIMIT ?", (FLUSH_LIMIT,)
        ).fetchall()
        if not rows:
            return 0
        shas = sorted({r["sha"] for r in rows})
        gone = [sha for sha in shas if not services.image_is_public(conn, sha)]
    if settings.cdn_purge and gone:
        try:
            purge_urls([url for sha in gone for url in image_urls(sha)])
        except httpx.HTTPError as exc:
            _retry_at = time.monotonic() + RETRY_SECONDS
            log.warning("CDN purge of %d images failed, retrying later: %s", len(gone), exc)
            return 0
    with db.connect() as conn:
        conn.execute("DELETE FROM cdn_purge WHERE id <= ?", (rows[-1]["id"],))
    if settings.cdn_purge and gone:
        log.info("purged %d images from the CDN", len(gone))
        return len(gone)
    return 0
