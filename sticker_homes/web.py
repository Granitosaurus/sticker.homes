"""Shared helpers for route handlers: current user, guards, flash messages, rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from litestar import Request
from litestar.connection import ASGIConnection
from litestar.exceptions import NotAuthorizedException, NotFoundException
from litestar.handlers.base import BaseRouteHandler
from litestar.middleware.rate_limit import RateLimitConfig
from litestar.response import Template

from . import db, services
from .config import REPO_URL, SITE_NAME, SOCIAL_HANDLE, SOCIAL_URL, settings


def client_ip(request: Request) -> str:
    # uvicorn runs with proxy_headers=True and only trusts X-Forwarded-For from
    # HOMES_TRUSTED_PROXIES, so this is the real client when behind the tunnel.
    return request.client.host if request.client else "unknown"


def _client_key(request: Request) -> str:
    return f"{request.url.path}:{client_ip(request)}"


def _throttled(request: Request) -> bool:
    """Rate-limit everyone except logged-in admins (who bulk-seed the library)."""
    return not services.is_admin(current_user(request))


# Attach with `middleware=write_rate_limit` on handlers that do outbound
# requests, store files or create rows for anyone who asks.
write_rate_limit = (
    [
        RateLimitConfig(
            rate_limit=("minute", settings.rate_limit),
            identifier_for_request=_client_key,
            check_throttle_handler=_throttled,
        ).middleware
    ]
    if settings.rate_limit > 0
    else []
)


def current_user(request: Request) -> dict | None:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    with db.read() as conn:
        user = services.get_user(conn, int(user_id))
    if user is None or user["banned"]:
        request.session.pop("user_id", None)
        return None
    return user


def require_login(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    if not connection.session.get("user_id"):
        raise NotAuthorizedException("Please log in first.")


def require_admin(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Guard: 404 (not 403) for non-admins, so the admin area isn't advertised."""
    user_id = connection.session.get("user_id")
    if not user_id:
        raise NotFoundException()
    with db.read() as conn:
        user = services.get_user(conn, int(user_id))
    if not services.is_admin(user):
        raise NotFoundException()


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append({"message": message, "kind": kind})


# The pictures shared links unfold into; pages about one home or sticker pass their own.
# Bump v after redrawing one (scripts/build_social.py): link previews are cached by URL.
SITE_CARD = {
    "path": "/static/social/site.jpg?v=1",
    "alt": "Every sticker needs a home: sticker.homes, make sticker sheets to print and cut",
}
GUIDE_CARD = {
    "path": "/static/social/guide.jpg?v=1",
    "alt": "How to print stickers: an animated guide with a smiling printer",
}


def _asset_version() -> str:
    """Release version plus the newest static file's mtime, so edited CSS/JS isn't served stale."""
    static = Path(__file__).parent / "static"
    try:
        newest = max(f.stat().st_mtime_ns for f in static.iterdir() if f.is_file())
    except (OSError, ValueError):
        return settings.version
    return f"{settings.version}-{newest // 10**9:x}"


def render(request: Request, template: str, status_code: int = 200, **context: Any) -> Template:
    flashes = request.session.pop("flash", []) if "session" in request.scope else []
    context.setdefault("user", None)
    return Template(
        template,
        status_code=status_code,
        context={
            "site_name": SITE_NAME,
            "repo_url": REPO_URL,
            "social_handle": SOCIAL_HANDLE,
            "social_url": SOCIAL_URL,
            "base_url": settings.base_url,
            "card": SITE_CARD,
            "fediverse_creator": SOCIAL_HANDLE,
            "version": _asset_version(),
            "flashes": flashes,
            "is_admin": services.is_admin(context.get("user")),
            "path": request.url.path,
            "themes": services.THEMES,
            **context,
        },
    )
