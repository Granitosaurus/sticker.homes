"""Bluesky login against a fake network: identity checks, DPoP, and what gets stored."""

import base64
import json

import httpx
import pytest
from conftest import csrf
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from sticker_homes import bluesky, db, outbound, services

DID = "did:plc:" + "a" * 24
PDS = "https://pds.example.com"
AS = "https://auth.example.com"


def unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def check_proof(proof: str, method: str, url: str) -> dict:
    """Verify the signature with the key in the header, as a server would."""
    head, body, sig = proof.split(".")
    header, claims = json.loads(unb64(head)), json.loads(unb64(body))
    jwk, raw = header["jwk"], unb64(sig)
    x, y = (int.from_bytes(unb64(jwk[k])) for k in ("x", "y"))
    key = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    signature = encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:]))
    key.verify(signature, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    assert (header["typ"], claims["htm"], claims["htu"]) == ("dpop+jwt", method, url)
    return claims


class FakeAtproto:
    def __init__(self) -> None:
        self.handle = "alice.example.com"
        self.claimed = "alice.example.com"  # what the DID document says
        self.sub = DID
        self.issuer = AS
        self.posts: list[tuple[str, dict]] = []

    def request(self, method, url, *, data=None, headers=None, **_):
        def reply(status=200, body=None, **extra):
            return outbound.Reply(status, httpx.Headers(extra), json.dumps(body or {}).encode())

        if method == "POST":
            claims = check_proof(headers["DPoP"], "POST", url)
            if claims.get("nonce") != "n1":
                return reply(400, **{"dpop-nonce": "n1"})
            self.posts.append((url, data))
        if url == f"https://plc.directory/{DID}":
            service = {
                "id": "#atproto_pds",
                "type": "AtprotoPersonalDataServer",
                "serviceEndpoint": PDS,
            }
            return reply(
                body={"id": DID, "alsoKnownAs": [f"at://{self.claimed}"], "service": [service]}
            )
        if url == f"{PDS}/.well-known/oauth-protected-resource":
            return reply(body={"authorization_servers": [AS]})
        if url == f"{AS}/.well-known/oauth-authorization-server":
            return reply(
                body={
                    "issuer": self.issuer,
                    "authorization_endpoint": f"{AS}/authorize",
                    "token_endpoint": f"{AS}/token",
                    "pushed_authorization_request_endpoint": f"{AS}/par",
                    "revocation_endpoint": f"{AS}/revoke",
                }
            )
        if url == f"{AS}/par":
            return reply(201, {"request_uri": "urn:req:1"})
        if url == f"{AS}/token":
            return reply(
                body={
                    "sub": self.sub,
                    "scope": "atproto",
                    "access_token": "at",
                    "token_type": "DPoP",
                }
            )
        if url == f"{AS}/revoke":
            return reply()
        if url.startswith(bluesky.APPVIEW):
            return reply(body={"displayName": "Alice", "avatar": "javascript:alert(1)"})
        raise AssertionError(url)


@pytest.fixture
def net(monkeypatch) -> FakeAtproto:
    fake = FakeAtproto()
    monkeypatch.setattr(outbound, "public_request", fake.request)
    monkeypatch.setattr(bluesky, "_dns_did", lambda handle: DID)
    return fake


def begin(client, handle="@Alice.example.com"):
    token = csrf(client, "/auth/login")
    return client.post(
        "/auth/bluesky",
        data={"handle": handle, "next": "/homes", "_csrf_token": token},
        follow_redirects=False,
    )


def callback(client, iss=AS, state=None):
    state = state or client.get_session_data()["bluesky"]["state"]
    return client.get(
        "/auth/bluesky/callback",
        params={"code": "c", "state": state, "iss": iss},
        follow_redirects=False,
    )


def user_for(acct):
    with db.read() as conn:
        return services.get_user_by_acct(conn, acct)


def test_login_creates_user_keyed_by_did_and_revokes(client, net):
    r = begin(client)
    assert r.headers["location"].startswith(f"{AS}/authorize?")
    assert "request_uri=urn%3Areq%3A1" in r.headers["location"]
    r = callback(client)
    assert r.headers["location"] == "/homes"
    user = user_for("alice.example.com")
    assert (user["instance"], user["remote_id"], user["display_name"]) == ("atproto", DID, "Alice")
    assert user["avatar_url"] == ""  # only https URLs are kept
    assert client.get_session_data()["user_id"] == user["id"]
    assert [u for u, _ in net.posts] == [f"{AS}/par", f"{AS}/token", f"{AS}/revoke"]
    assert client.get("/user/alice.example.com").status_code == 200

    # a new handle is the same account
    net.handle = net.claimed = "alice.example.org"
    client.set_session_data({"user_id": None})
    begin(client, net.handle)
    callback(client)
    assert user_for("alice.example.org")["id"] == user["id"]


@pytest.mark.parametrize(
    "change", [{"claimed": "mallory.example.com"}, {"issuer": "https://evil.example.com"}]
)
def test_identity_that_does_not_check_out_never_redirects(client, net, change):
    vars(net).update(change)
    assert begin(client).headers["location"].startswith("/auth/login")
    assert not net.posts


def test_callback_rejects_wrong_account_state_and_issuer(client, net):
    net.sub = "did:plc:" + "b" * 24
    begin(client)
    assert callback(client).headers["location"] == "/auth/login"
    assert user_for("alice.example.com") is None

    net.sub = DID
    for bad in ({"iss": "https://evil.example.com"}, {"state": "nope"}):
        begin(client)
        assert callback(client, **bad).headers["location"] == "/auth/login"
        assert user_for("alice.example.com") is None


def test_handle_input():
    assert bluesky.normalize_handle("alice") == "alice.bsky.social"
    assert bluesky.normalize_handle("https://bsky.app/profile/Alice.dev") == "alice.dev"
    for bad in ("", "a@b.social", "127.0.0.1", "box.local", "a.b/c", "a.b?x=1"):
        with pytest.raises(bluesky.BlueskyError):
            bluesky.normalize_handle(bad)


def test_public_request_refuses_private_and_plain_http():
    for url in ("https://127.0.0.1/", "http://example.com/", "https://example.com:8443/"):
        with pytest.raises(outbound.OutboundError):
            outbound.public_request("GET", url, max_bytes=10, deadline=1)


def test_client_metadata(client, monkeypatch):
    monkeypatch.setattr(bluesky.settings, "base_url", "https://sticker.homes")
    meta = client.get("/oauth/client-metadata.json").json()
    assert meta["client_id"] == "https://sticker.homes/oauth/client-metadata.json"
    assert meta["redirect_uris"] == ["https://sticker.homes/auth/bluesky/callback"]
    assert meta["dpop_bound_access_tokens"] is True and meta["scope"] == "atproto"


def test_lookalike_unicode_domain_is_not_confused(monkeypatch):
    seen = {}
    monkeypatch.setattr(outbound, "public_ip", lambda host, port: seen.update(ip=host) or "1.1.1.1")
    monkeypatch.setattr(
        outbound, "request", lambda *a, **kw: seen.update(sni=kw["extensions"]["sni_hostname"])
    )
    outbound.public_request("GET", "https://xn--fa-hia.de/", max_bytes=10, deadline=1)
    assert seen == {"ip": "xn--fa-hia.de", "sni": "xn--fa-hia.de"}


def test_malformed_punycode_handle_is_just_not_found(monkeypatch):
    monkeypatch.setattr(bluesky, "_dns_did", lambda handle: None)
    monkeypatch.setattr(outbound, "public_ip", lambda host, port: "1.1.1.1")
    monkeypatch.setattr(
        outbound, "request", lambda *a, **kw: outbound.Reply(404, httpx.Headers(), b"")
    )
    with pytest.raises(bluesky.BlueskyError):
        bluesky.resolve_handle("xn--zzzzzz.com")


def test_failed_profile_lookup_keeps_the_stored_one(client, net, monkeypatch):
    begin(client)
    callback(client)
    real = bluesky._json

    def appview_down(url):
        if url.startswith(bluesky.APPVIEW):
            raise outbound.OutboundError("down")
        return real(url)

    monkeypatch.setattr(bluesky, "_json", appview_down)
    client.set_session_data({"user_id": None})
    begin(client)
    callback(client)
    assert user_for("alice.example.com")["display_name"] == "Alice"
