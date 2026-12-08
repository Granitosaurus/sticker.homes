"""Login with Bluesky, or any atproto account (https://atproto.com/specs/oauth).

Unlike Mastodon there is no app registration: the site publishes one client
metadata document and its URL *is* the client id. A login goes

    handle -> DID -> DID document -> the user's PDS -> its authorization server
    -> PAR -> the user approves there -> token (DPoP-bound) -> `sub` is the DID

We only authenticate (scope `atproto`): the profile is public, so the token is
never used to read anything and is revoked at once.

Every host along the way is named by the visitor or by a server they chose, so
all requests go through `outbound.public_request`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlencode, urlsplit, urlunsplit

import dns.exception
import dns.resolver
import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from . import outbound
from .config import SITE_NAME, settings
from .mastodon import RemoteAccount, safe_https_url

# `users.instance` for these accounts; `remote_id` is the DID, which survives
# handle changes and moves between servers. It has no dot, so no Mastodon
# server can be called this.
INSTANCE = "atproto"
SCOPE = "atproto"
PLC_DIRECTORY = "https://plc.directory"
APPVIEW = "https://public.api.bsky.app"
DEFAULT_DOMAIN = "bsky.social"
DEADLINE_SECONDS = 10.0  # per request
FLOW_SECONDS = 25.0  # for all the requests of one half of a login together
MAX_REPLY_BYTES = 256 * 1024
MAX_REDIRECTS = 3

# A handle is a domain name. Nothing else may end up in an `acct`.
HANDLE_RE = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
RESERVED_TLDS = frozenset("alt arpa example internal invalid local localhost onion test".split())
PLC_RE = re.compile(r"^did:plc:[a-z2-7]{24}$")


class BlueskyError(Exception):
    pass


_give_up_at: ContextVar[float | None] = ContextVar("give_up_at", default=None)


@contextmanager
def _budget() -> Iterator[None]:
    """A login chains many requests to servers the visitor chose; bound the total."""
    reset = _give_up_at.set(time.monotonic() + FLOW_SECONDS)
    try:
        yield
    finally:
        _give_up_at.reset(reset)


def _time_left(most: float = DEADLINE_SECONDS) -> float:
    end = _give_up_at.get()
    return most if end is None else max(0.0, min(most, end - time.monotonic()))


# ------------------------------------------------------------------- identity


def _valid_handle(value: str) -> bool:
    return (
        len(value) <= 253
        and HANDLE_RE.match(value) is not None
        and value.rsplit(".", 1)[-1] not in RESERVED_TLDS
    )


def normalize_handle(raw: str) -> str:
    """Accept '@Alice.bsky.social', a bsky.app profile URL, or just 'alice'."""
    value = raw.strip().lower()
    value = re.sub(r"^(https?://)?bsky\.app/profile/", "", value)
    value = value.removeprefix("at://").lstrip("@").strip("/. ")
    if value and "." not in value:
        value = f"{value}.{DEFAULT_DOMAIN}"
    if not _valid_handle(value):
        raise BlueskyError("That does not look like a Bluesky handle.")
    return value


def _json(url: str) -> dict:
    """GET a JSON object; HTTPError or ValueError otherwise."""
    reply = outbound.public_request("GET", url, max_bytes=MAX_REPLY_BYTES, deadline=_time_left())
    if reply.status != 200:
        raise outbound.OutboundError(f"the server answered {reply.status}")
    data = json.loads(reply.body)
    if not isinstance(data, dict):
        raise ValueError("unexpected reply")
    return data


def _dns_did(handle: str) -> str | None:
    """The `_atproto.<handle>` TXT record, how most custom-domain handles are set up."""
    try:
        answer = dns.resolver.resolve(f"_atproto.{handle}", "TXT", lifetime=_time_left(5.0))
    except dns.exception.DNSException:
        return None
    dids = set()
    for record in answer:
        text = b"".join(record.strings).decode("utf-8", "replace")
        if text.startswith("did="):
            dids.add(text.removeprefix("did="))
    return dids.pop() if len(dids) == 1 else None


def _https_did(handle: str) -> str | None:
    """`https://<handle>/.well-known/atproto-did`, how *.bsky.social handles are set up."""
    url = f"https://{handle}/.well-known/atproto-did"
    try:
        for _ in range(MAX_REDIRECTS + 1):
            reply = outbound.public_request("GET", url, max_bytes=2048, deadline=_time_left())
            if not 300 <= reply.status < 400:
                break
            url = str(httpx.URL(url).join(reply.headers.get("location", "")))
        if reply.status != 200:
            return None
        return reply.body.decode("ascii").strip()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None


def resolve_handle(handle: str) -> str:
    did = _dns_did(handle) or _https_did(handle)
    if not did:
        raise BlueskyError(f"Couldn't find the account {handle}.")
    return did


def _did_document_url(did: str) -> str:
    if PLC_RE.match(did):
        return f"{PLC_DIRECTORY}/{did}"
    if did.startswith("did:web:") and _valid_handle(host := did.removeprefix("did:web:")):
        return f"https://{host}/.well-known/did.json"
    raise BlueskyError("That account uses an identity type we don't support.")


def _origin(url: object) -> str:
    """A bare https origin on the default port, or ValueError."""
    if not isinstance(url, str):
        raise ValueError("missing server address")
    u = urlsplit(url)
    if u.scheme != "https" or u.path not in ("", "/") or u.query or u.fragment:
        raise ValueError("not a server address")
    if "@" in u.netloc or u.port not in (None, 443) or not u.hostname:
        raise ValueError("not a server address")
    return f"https://{u.hostname}"


def resolve_pds(did: str, handle: str) -> str:
    """The account's server, after checking the DID document claims the handle back."""
    try:
        doc = _json(_did_document_url(did))
        if doc.get("id") != did:
            raise ValueError("wrong document")
        names = [
            a.removeprefix("at://").lower()
            for a in doc.get("alsoKnownAs", [])
            if isinstance(a, str) and a.startswith("at://")
        ]
        if names[:1] != [handle]:
            raise BlueskyError(f"{handle} isn't the current handle of that account.")
        for service in doc.get("service", []):
            if (
                str(service.get("id", "")).endswith("#atproto_pds")
                and service.get("type") == "AtprotoPersonalDataServer"
            ):
                return _origin(service.get("serviceEndpoint"))
        raise ValueError("no server listed")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise BlueskyError(f"Couldn't look up {handle}: {exc}") from exc


def auth_server(pds: str) -> dict:
    """Metadata of the authorization server the PDS delegates to (bsky.social for most)."""
    try:
        resource = _json(f"{pds}/.well-known/oauth-protected-resource")
        issuer = _origin(resource["authorization_servers"][0])
        meta = _json(f"{issuer}/.well-known/oauth-authorization-server")
        if _origin(meta["issuer"]) != issuer:
            raise ValueError("issuer mismatch")
        endpoints = {
            name: safe_https_url(meta[f"{name}_endpoint"])
            for name in ("authorization", "token", "pushed_authorization_request")
        }
        if not all(endpoints.values()):
            raise ValueError("endpoints must be https")
        return {
            "issuer": meta["issuer"],
            "revocation": safe_https_url(meta.get("revocation_endpoint")),
            **endpoints,
        }
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
        raise BlueskyError(f"Couldn't start a login with that server: {exc}") from exc


# --------------------------------------------------------------------- client


def redirect_uri() -> str:
    url = settings.url("/auth/bluesky/callback")
    # Development: atproto only allows loopback redirects by IP, not by name.
    return url.replace("http://localhost", "http://127.0.0.1", 1)


def client_id() -> str:
    """The metadata URL, or the spec's `http://localhost` stand-in when not on https."""
    if settings.base_url.startswith("https://"):
        return settings.url("/oauth/client-metadata.json")
    return "http://localhost?" + urlencode({"redirect_uri": redirect_uri(), "scope": SCOPE})


def client_metadata() -> dict:
    return {
        "client_id": client_id(),
        "client_name": SITE_NAME,
        "client_uri": settings.base_url,
        "application_type": "web",
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "redirect_uris": [redirect_uri()],
        "scope": SCOPE,
        "token_endpoint_auth_method": "none",
        "dpop_bound_access_tokens": True,
    }


# ----------------------------------------------------------------------- DPoP


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _segment(value: dict) -> str:
    return _b64(json.dumps(value, separators=(",", ":")).encode())


def dpop_proof(key: ec.EllipticCurvePrivateKey, method: str, url: str, nonce: str = "") -> str:
    """A signed JWT proving we hold the key the token is bound to (RFC 9449)."""
    point = key.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64(point.x.to_bytes(32)),
        "y": _b64(point.y.to_bytes(32)),
    }
    claims = {
        "jti": secrets.token_urlsafe(16),
        "htm": method,
        "htu": urlunsplit(urlsplit(url)._replace(query="", fragment="")),
        "iat": int(time.time()),
    }
    if nonce:
        claims["nonce"] = nonce
    signed = f"{_segment({'typ': 'dpop+jwt', 'alg': 'ES256', 'jwk': jwk})}.{_segment(claims)}"
    r, s = decode_dss_signature(key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{signed}.{_b64(r.to_bytes(32) + s.to_bytes(32))}"


def _post(
    url: str, data: dict[str, str], key: ec.EllipticCurvePrivateKey, nonce: str = ""
) -> tuple[outbound.Reply, str]:
    """POST with DPoP. Servers demand a nonce they hand out in a refusal, so retry once."""
    for _ in range(2):
        reply = outbound.public_request(
            "POST",
            url,
            data=data,
            headers={"DPoP": dpop_proof(key, "POST", url, nonce)},
            max_bytes=MAX_REPLY_BYTES,
            deadline=_time_left(),
        )
        fresh = reply.headers.get("dpop-nonce", "")
        if reply.status not in (400, 401) or not fresh or fresh == nonce:
            return reply, fresh or nonce
        nonce = fresh
    return reply, nonce


# ----------------------------------------------------------------------- flow


@_budget()
def start(handle: str) -> tuple[str, dict]:
    """(where to send the browser, what to keep in the session until it returns)."""
    did = resolve_handle(handle)
    server = auth_server(resolve_pds(did, handle))
    key = ec.generate_private_key(ec.SECP256R1())
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    params = {
        "client_id": client_id(),
        "response_type": "code",
        "redirect_uri": redirect_uri(),
        "scope": SCOPE,
        "state": state,
        "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
        "login_hint": handle,
    }
    try:
        reply, nonce = _post(server["pushed_authorization_request"], params, key)
        if reply.status not in (200, 201):
            raise outbound.OutboundError(f"the server answered {reply.status}")
        request_uri = str(json.loads(reply.body)["request_uri"])
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise BlueskyError(f"Couldn't start a login with {server['issuer']}: {exc}") from exc
    query = urlencode({"client_id": params["client_id"], "request_uri": request_uri})
    pending = {
        "state": state,
        "verifier": verifier,
        "nonce": nonce,
        # The session cookie is encrypted, so the one-login key can ride in it.
        "key": str(key.private_numbers().private_value),
        "did": did,
        "handle": handle,
        "issuer": server["issuer"],
        "token_endpoint": server["token"],
        "revocation_endpoint": server["revocation"],
    }
    joiner = "&" if "?" in server["authorization"] else "?"
    return f"{server['authorization']}{joiner}{query}", pending


@_budget()
def finish(pending: dict, code: str) -> RemoteAccount:
    """Trade the code for proof of who logged in. The caller checks `state` and `iss`."""
    key = ec.derive_private_key(int(pending["key"]), ec.SECP256R1())
    try:
        reply, nonce = _post(
            pending["token_endpoint"],
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(),
                "client_id": client_id(),
                "code_verifier": pending["verifier"],
            },
            key,
            pending["nonce"],
        )
        if reply.status != 200:
            raise outbound.OutboundError(f"the server answered {reply.status}")
        token = json.loads(reply.body)
        if not isinstance(token, dict):
            raise ValueError("unexpected reply")
        _revoke(pending, token, key, nonce)
        # `sub` is only worth something because this server is the one the DID
        # document of this very account pointed us to.
        if token["sub"] != pending["did"] or SCOPE not in str(token["scope"]).split():
            raise BlueskyError("The server logged in a different account than you asked for.")
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise BlueskyError(f"Login with {pending['issuer']} failed: {exc}") from exc
    return profile(pending["did"], pending["handle"])


def _revoke(pending: dict, token: dict, key: ec.EllipticCurvePrivateKey, nonce: str) -> None:
    """Best effort: end the session we just opened. The token is never stored."""
    value = token.get("refresh_token") or token.get("access_token")
    if not pending["revocation_endpoint"] or not value:
        return
    try:
        _post(
            pending["revocation_endpoint"],
            {"token": str(value), "client_id": client_id()},
            key,
            nonce,
        )
    except httpx.HTTPError:
        pass


def profile(did: str, handle: str) -> RemoteAccount:
    """Name and avatar from Bluesky's public API; the handle alone if that fails."""
    try:
        data = _json(f"{APPVIEW}/xrpc/app.bsky.actor.getProfile?{urlencode({'actor': did})}")
        found = True
    except (httpx.HTTPError, ValueError):
        data, found = {}, False
    display_name, created_at = data.get("displayName"), data.get("createdAt")
    return RemoteAccount(
        remote_id=did,
        username=handle,
        display_name=(display_name if isinstance(display_name, str) else "")[:200] or handle,
        avatar_url=safe_https_url(data.get("avatar")),
        profile_url=f"https://bsky.app/profile/{handle}",
        created_at=created_at if isinstance(created_at, str) else None,
        partial=not found,
    )
