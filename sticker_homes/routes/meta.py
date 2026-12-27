"""Machine-facing endpoints: robots.txt, the sitemap and the Bluesky OAuth client metadata."""

from __future__ import annotations

from xml.sax.saxutils import escape

from litestar import Response, get

from .. import bluesky, db, services
from ..config import settings


@get("/oauth/client-metadata.json", sync_to_thread=False)
def oauth_client_metadata() -> dict:
    """Fetched by a user's authorization server: the URL of this is our client id."""
    return bluesky.client_metadata()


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
    urls = [
        f"<url><loc>{escape(settings.url('/'))}</loc></url>",
        f"<url><loc>{escape(settings.url('/library'))}</loc></url>",
        f"<url><loc>{escape(settings.url('/guide'))}</loc></url>",
        f"<url><loc>{escape(settings.url('/terms'))}</loc></url>",
    ]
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
