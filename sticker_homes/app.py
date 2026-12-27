"""Litestar application factory."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import anyio
from litestar import Litestar, Request
from litestar.config.csrf import CSRFConfig
from litestar.di import Provide
from litestar.exceptions import HTTPException, NotAuthorizedException
from litestar.middleware.session.client_side import CookieBackendConfig
from litestar.plugins.jinja import JinjaTemplateEngine
from litestar.response import Redirect, Response
from litestar.static_files import create_static_files_router
from litestar.template.config import TemplateConfig
from litestar.types import ASGIApp, Message, Receive, Scope, Send

from . import cdn, db, services, webstats
from . import render as render_mod
from .config import settings
from .routes import admin, api, auth, meta, pages
from .web import current_user, render

log = logging.getLogger("sticker_homes")
HERE = Path(__file__).parent
LOOP_INTERVAL_SECONDS = 2
PRUNE_EVERY_SECONDS = 3600


async def background_loop() -> None:
    """Build queued PDF exports one at a time; purge CDN copies; prune old builds hourly."""
    last_prune = 0.0
    loop = asyncio.get_running_loop()
    while True:
        try:
            await anyio.to_thread.run_sync(cdn.flush)
            while await render_mod.run_next_export() is not None:
                pass
            if loop.time() - last_prune > PRUNE_EVERY_SECONDS:
                last_prune = loop.time()

                def prune() -> int:
                    with db.connect() as conn:
                        return services.prune_exports(conn)

                if n := await anyio.to_thread.run_sync(prune):
                    log.info("pruned %d old exports", n)
        except Exception:  # noqa: BLE001 - never let the loop die
            log.exception("background loop failed")
        await asyncio.sleep(LOOP_INTERVAL_SECONDS)


def stats_events() -> dict[str, int]:
    """Aggregate activity counts for the operator dashboard (numbers only, no content)."""
    since = db.iso(db.now() - timedelta(hours=24))

    with db.read() as conn:

        def count(sql: str, *args: str) -> int:
            return conn.execute(sql.replace("COUNT(*)", "COUNT(*) AS n"), args).fetchone()["n"]

        return {
            "users_total": count("SELECT COUNT(*) FROM users"),
            "users_new_24h": count("SELECT COUNT(*) FROM users WHERE created_at >= ?", since),
            "logins_24h": count("SELECT COUNT(*) FROM users WHERE last_login_at >= ?", since),
            "stickers_total": count("SELECT COUNT(*) FROM stickers"),
            "stickers_new_24h": count("SELECT COUNT(*) FROM stickers WHERE created_at >= ?", since),
            "homes_total": count("SELECT COUNT(*) FROM homes"),
            "homes_new_24h": count("SELECT COUNT(*) FROM homes WHERE created_at >= ?", since),
            "exports_24h": count("SELECT COUNT(*) FROM exports WHERE created_at >= ?", since),
            "exports_failed_24h": count(
                "SELECT COUNT(*) FROM exports WHERE status = 'failed' AND created_at >= ?", since
            ),
            "claims_24h": count("SELECT COUNT(*) FROM claims WHERE created_at >= ?", since),
        }


stats = webstats.Stats("sticker.homes", settings.version, events=stats_events)


@asynccontextmanager
async def lifespan(app: Litestar) -> AsyncIterator[None]:
    db.init_db()
    if settings.cdn_edge_ttl > settings.image_edge_ttl:
        log.warning(
            "HOMES_CDN_EDGE_TTL=%d needs HOMES_CDN_ZONE_ID and HOMES_CDN_API_TOKEN; using %ds",
            settings.cdn_edge_ttl,
            settings.image_edge_ttl,
        )
    with db.connect() as conn:
        if n := services.recover_exports(conn):
            log.info("re-queued %d interrupted exports", n)
    tasks = [asyncio.create_task(background_loop())]
    if settings.stats_dir:
        tasks.append(asyncio.create_task(webstats.writer(stats, Path(settings.stats_dir))))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()


def http_exception_handler(request: Request, exc: HTTPException) -> Response:
    if isinstance(exc, NotAuthorizedException):
        return Redirect(f"/auth/login?next={request.url.path}")
    try:
        user = current_user(request)
    except Exception:  # noqa: BLE001
        user = None
    return render(
        request,
        "error.html.jinja",
        status_code=exc.status_code,
        user=user,
        code=exc.status_code,
        detail=exc.detail,
    )


def _configure_jinja(engine: JinjaTemplateEngine) -> None:
    env = engine.engine

    def human(value: str | None) -> str:
        parsed = db.parse_iso(value)
        return parsed.strftime("%Y-%m-%d %H:%M UTC") if parsed else ""

    def mb(value: int | None) -> str:
        return f"{(value or 0) / 2**20:.1f} MB"

    def snippet(value: str | None, limit: int = 200) -> str:
        """One line of at most `limit` characters, for meta descriptions."""
        text = " ".join((value or "").split())
        return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(".,;:") + "…"

    env.filters.update(human=human, mb=mb, snippet=snippet)
    env.globals.update(
        home_url=services.home_url,
        home_visibility=services.home_visibility,
        sticker_detail=services.sticker_detail,
        claim_kinds=services.CLAIM_KINDS,
    )


session_config = CookieBackendConfig(
    secret=settings.session_secret,
    secure=settings.base_url.startswith("https://"),
    max_age=60 * 60 * 24 * 30,
)

# All JS/CSS is served from /static (no inline scripts, styles or event
# handlers in the templates), which is what lets the CSP be this strict.
# img-src allows any https host because avatars come from users' servers;
# blob: is for the local previews of files picked for upload.
# form-action needs https: because browsers apply it to the redirect after
# the login POSTs, which go to the user's Mastodon or Bluesky server.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' https: data: blob:",
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self' https:",
        "frame-ancestors 'none'",
    ]
)


def security_headers() -> dict[str, str]:
    headers = {
        "content-security-policy": CONTENT_SECURITY_POLICY,
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "strict-origin-when-cross-origin",
        "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
    }
    if settings.base_url.startswith("https://"):
        headers["strict-transport-security"] = "max-age=31536000; includeSubDomains"
    return headers


def security_headers_middleware(app: ASGIApp) -> ASGIApp:
    """Add the security headers to *every* HTTP response.

    A plain ASGI wrapper rather than Litestar's ``response_headers`` because the
    latter is skipped for responses built by exception handlers (404/403/429
    pages), and those must be covered too.
    """
    extra = [(k.encode(), v.encode()) for k, v in security_headers().items()]

    async def middleware(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers.extend((k, v) for k, v in extra if k not in present)
                message["headers"] = headers
            await send(message)

        await app(scope, receive, send_with_headers)

    return middleware


def no_cookies_on_shared_cache(app: ASGIApp) -> ASGIApp:
    """Drop Set-Cookie from responses that shared caches may keep (public images).

    The session and CSRF middlewares can add a cookie to any response. Cloudflare won't
    cache a response that sets one, and no cache should ever hand one person's cookie to
    the next. A public image needs no cookie: the next page view sets it.
    """

    async def middleware(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        async def send_without_cookies(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                cache = b",".join(v for k, v in headers if k.lower() == b"cache-control")
                if b"public" in cache.lower():
                    message["headers"] = [(k, v) for k, v in headers if k.lower() != b"set-cookie"]
            await send(message)

        await app(scope, receive, send_without_cookies)

    return middleware


def answer_head(app: ASGIApp) -> ASGIApp:
    """Answer HEAD like GET, minus the body: link checkers and some previews send it first,
    and Litestar's GET handlers refuse it (405). Wraps the whole app, since the refusal
    happens in routing, before any middleware."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await app(scope, receive, send)
            return

        async def send_without_body(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await app({**scope, "method": "GET"}, receive, send_without_body)

    return wrapped


def create_app() -> Litestar:
    return Litestar(
        route_handlers=[
            # Handlers live in Routers on purpose: registering a sync_to_thread handler directly
            # on the app when GET and POST share a path makes Litestar 2.24 wrap it twice.
            pages.router,
            api.router,
            admin.router,
            auth.router,
            meta.oauth_client_metadata,
            meta.favicon,
            meta.robots,
            meta.sitemap,
            create_static_files_router(path="/static", directories=[HERE / "static"]),
        ],
        template_config=TemplateConfig(
            directory=HERE / "templates",
            engine=JinjaTemplateEngine,
            engine_callback=_configure_jinja,
        ),
        middleware=[
            security_headers_middleware,
            no_cookies_on_shared_cache,
            session_config.middleware,
        ],
        csrf_config=CSRFConfig(
            secret=settings.secret_key, cookie_secure=settings.base_url.startswith("https://")
        ),
        dependencies={"user": Provide(current_user, sync_to_thread=True)},
        exception_handlers={HTTPException: http_exception_handler},
        lifespan=[lifespan],
        debug=settings.debug,
        openapi_config=None,  # public site, no API docs
        # Upload routes raise this themselves (pages.UPLOAD_MAX_BODY).
        request_max_body_size=1024 * 1024,
    )


app = create_app()
app.asgi_handler = answer_head(app.asgi_handler)
webstats.install(app, stats)  # counts everything, including 404s and 429s
