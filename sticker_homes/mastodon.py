"""Minimal Mastodon OAuth + API client (sync httpx; handlers run in a thread)."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from . import db, outbound
from .config import MASTODON_SCOPES, SITE_NAME, settings

INSTANCE_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
# Mastodon usernames are [A-Za-z0-9_]; anything else came from a server we
# don't trust and must not end up in an `acct` (which admins ban by) or a DM.
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
DEADLINE_SECONDS = 15.0  # for the whole request, however slowly the server answers
MAX_REPLY_BYTES = 256 * 1024


class MastodonError(Exception):
    pass


def _require_public(instance: str) -> None:
    """Refuse instance hosts that are IP literals or resolve to non-public addresses."""
    try:
        ipaddress.ip_address(instance)
    except ValueError:
        pass
    else:
        raise MastodonError("That does not look like a Mastodon server name.")
    try:
        infos = socket.getaddrinfo(instance, 443, type=socket.SOCK_STREAM)
        addrs = [ipaddress.ip_address(i[4][0]) for i in infos]
    except (OSError, UnicodeError) as exc:
        raise MastodonError(f"Couldn't find {instance}.") from exc
    if not addrs or any(not a.is_global or a.is_multicast for a in addrs):
        raise MastodonError("That server isn't on the public internet.")


def _call(method: str, url: str, **kwargs) -> dict:
    """A JSON object from an instance; HTTPError or ValueError otherwise."""
    reply = outbound.request(
        method, url, max_bytes=MAX_REPLY_BYTES, deadline=DEADLINE_SECONDS, **kwargs
    )
    if reply.status != 200:
        raise outbound.OutboundError(f"the server answered {reply.status}")
    data = json.loads(reply.body)
    if not isinstance(data, dict):
        raise ValueError("unexpected reply")
    return data


def normalize_instance(raw: str) -> str:
    """Normalise user input like 'https://fosstodon.org/' or '@user@fosstodon.org' to a host."""
    value = raw.strip().lower()
    value = re.sub(r"^https?://", "", value)
    if "@" in value:
        value = value.rsplit("@", 1)[-1]
    value = value.split("/", 1)[0].strip(". ")
    if not INSTANCE_RE.match(value):
        raise MastodonError("That does not look like a Mastodon server name.")
    return value


def redirect_uri() -> str:
    return settings.url("/auth/callback")


def get_or_register_app(instance: str) -> dict:
    """Dynamic client registration: one OAuth app per instance, cached in the db.

    Opens its own short transactions: registering talks to a server the visitor
    named, which must never happen while the database is locked.
    """
    uri = redirect_uri()
    query = "SELECT * FROM mastodon_apps WHERE instance = ?"
    with db.read() as conn:
        app = conn.execute(query, (instance,)).fetchone()
    if app and app["redirect_uri"] == uri and app["scopes"] == MASTODON_SCOPES:
        return app
    _require_public(instance)
    try:
        data = _call(
            "POST",
            f"https://{instance}/api/v1/apps",
            data={
                "client_name": SITE_NAME,
                "redirect_uris": uri,
                "scopes": MASTODON_SCOPES,
                "website": settings.base_url,
            },
        )
        client_id, client_secret = str(data["client_id"]), str(data["client_secret"])
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise MastodonError(f"Could not register with {instance}: {exc}") from exc
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO mastodon_apps
                 (instance, client_id, client_secret, redirect_uri, scopes, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(instance) DO UPDATE SET client_id=excluded.client_id,
                 client_secret=excluded.client_secret, redirect_uri=excluded.redirect_uri,
                 scopes=excluded.scopes, created_at=excluded.created_at""",
            (instance, client_id, client_secret, uri, MASTODON_SCOPES, db.iso(db.now())),
        )
        return conn.execute(query, (instance,)).fetchone()


def authorize_url(app: dict, state: str) -> str:
    query = urlencode(
        {
            "client_id": app["client_id"],
            "redirect_uri": app["redirect_uri"],
            "response_type": "code",
            "scope": app["scopes"],
            "state": state,
        }
    )
    return f"https://{app['instance']}/oauth/authorize?{query}"


def exchange_code(app: dict, code: str) -> str:
    _require_public(app["instance"])
    try:
        data = _call(
            "POST",
            f"https://{app['instance']}/oauth/token",
            data={
                "client_id": app["client_id"],
                "client_secret": app["client_secret"],
                "redirect_uri": app["redirect_uri"],
                "grant_type": "authorization_code",
                "code": code,
                "scope": app["scopes"],
            },
        )
        return str(data["access_token"])
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise MastodonError(f"Login with {app['instance']} failed: {exc}") from exc


@dataclass(slots=True)
class RemoteAccount:
    remote_id: str
    username: str
    display_name: str
    avatar_url: str
    profile_url: str
    created_at: str | None
    partial: bool = False  # the profile couldn't be read: keep what we already have


def safe_https_url(value: object, fallback: str = "") -> str:
    """Only ever put ``https://`` URLs from a remote server into ``href``/``src``.

    Anyone can run a Mastodon-compatible server, so its profile/avatar URLs are
    attacker-controlled; a ``javascript:`` URL here would be stored XSS.
    """
    if isinstance(value, str) and value.startswith("https://") and len(value) <= 2048:
        return value
    return fallback


def account_from_json(instance: str, data: dict) -> RemoteAccount:
    username = data["username"]
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        raise MastodonError(f"{instance} returned an invalid username.")
    display_name = data.get("display_name")
    created_at = data.get("created_at")
    return RemoteAccount(
        remote_id=str(data["id"]),
        username=username,
        display_name=(display_name if isinstance(display_name, str) else "")[:200] or username,
        avatar_url=safe_https_url(data.get("avatar_static") or data.get("avatar")),
        profile_url=safe_https_url(data.get("url"), f"https://{instance}/@{username}"),
        created_at=created_at if isinstance(created_at, str) else None,
    )


def verify_credentials(instance: str, token: str) -> RemoteAccount:
    _require_public(instance)
    try:
        data = _call(
            "GET",
            f"https://{instance}/api/v1/accounts/verify_credentials",
            headers={"Authorization": f"Bearer {token}"},
        )
        return account_from_json(instance, data)
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise MastodonError(f"Could not read your profile from {instance}: {exc}") from exc


def revoke_token(app: dict, token: str) -> None:
    """Best effort: the token has done its one job (reading the profile), so drop it server-side.

    We never store it, so a failure here only leaves an unused token on the
    user's Mastodon "Authorized apps" page.
    """
    try:
        _require_public(app["instance"])
        outbound.request(
            "POST",
            f"https://{app['instance']}/oauth/revoke",
            data={
                "client_id": app["client_id"],
                "client_secret": app["client_secret"],
                "token": token,
            },
            max_bytes=MAX_REPLY_BYTES,
            deadline=DEADLINE_SECONDS,
        )
    except (httpx.HTTPError, MastodonError):
        pass
