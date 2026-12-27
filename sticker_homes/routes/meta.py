"""Machine-facing endpoints: robots.txt, the sitemap and the Bluesky OAuth client metadata."""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

from litestar import Response, get

from .. import bluesky, db, generators, services
from ..config import settings

FAVICON = Path(__file__).parent.parent / "static" / "favicon.ico"


@get("/oauth/client-metadata.json", sync_to_thread=False)
def oauth_client_metadata() -> dict:
    """Fetched by a user's authorization server: the URL of this is our client id."""
    return bluesky.client_metadata()


@get("/favicon.ico", sync_to_thread=False)
def favicon() -> Response:
    """Browsers, feed readers and link previews ask for it here whatever the page says."""
    return Response(
        FAVICON.read_bytes(),
        media_type="image/x-icon",
        headers={"cache-control": "public, max-age=86400"},
    )


@get("/robots.txt", sync_to_thread=False)
def robots() -> Response:
    body = (
        "User-agent: *\nAllow: /\nDisallow: /auth/\nDisallow: /api/\nDisallow: /admin\n"
        "Disallow: /homes\nDisallow: /exports/\n\n"
        f"Sitemap: {settings.url('/sitemap.xml')}\n"
    )
    return Response(body, media_type="text/plain")


@get("/sitemap.xml", sync_to_thread=True)
def sitemap() -> Response:
    with db.read() as conn:
        homes = services.public_homes(conn, 5000)
    pages = ["/", "/library", "/houses", "/guide", "/about", "/build"]
    pages += [f"/build/{g['id']}" for g in generators.available()]
    if settings.extract_enabled:
        pages.append("/extract")
    pages.append("/terms")
    pages += [f"/user/{acct}" for acct in dict.fromkeys(h["owner_acct"] for h in homes)]
    urls = [f"<url><loc>{escape(settings.url(p))}</loc></url>" for p in pages]
    for h in homes:
        urls.append(
            f"<url><loc>{escape(settings.url(services.home_url(h)))}</loc>"
            f"<lastmod>{h['updated_at'][:10]}</lastmod></url>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls)
        + "\n</urlset>\n"
    )
    return Response(body, media_type="application/xml")
