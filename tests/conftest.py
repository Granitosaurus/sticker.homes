import io
import os
import re
from collections.abc import Iterator

import pytest

os.environ["HOMES_DATA_DIR"] = ""  # replaced per test below
os.environ["HOMES_BASE_URL"] = "http://testserver"
os.environ["HOMES_SECRET_KEY"] = "test-secret"
os.environ["HOMES_RATE_LIMIT"] = "0"  # one app for the whole run; limits would carry across tests
os.environ["HOMES_MIN_FREE_GB"] = "0"
os.environ["HOMES_RENDER_WORKERS"] = "2"

from litestar.testing import TestClient  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from sticker_homes import db, mastodon, services  # noqa: E402
from sticker_homes.app import app, session_config  # noqa: E402
from sticker_homes.config import settings  # noqa: E402


class FakeMastodon:
    def __init__(self) -> None:
        self.accounts: dict[str, mastodon.RemoteAccount] = {}
        self.revoked: list[str] = []

    def get_or_register_app(self, conn, instance):
        return {
            "instance": instance,
            "client_id": "cid",
            "client_secret": "sec",
            "redirect_uri": settings.url("/auth/callback"),
            "scopes": "read:accounts",
        }

    def exchange_code(self, app, code):
        return f"token-for-{code}"

    def verify_credentials(self, instance, token):
        return self.accounts[token]

    def revoke_token(self, app, token):
        self.revoked.append(token)


@pytest.fixture
def fake(monkeypatch) -> FakeMastodon:
    fm = FakeMastodon()
    for name in ("get_or_register_app", "exchange_code", "verify_credentials", "revoke_token"):
        monkeypatch.setattr(mastodon, name, getattr(fm, name))
    return fm


@pytest.fixture
def client(tmp_path, monkeypatch, fake) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db.init_db()
    with TestClient(app=app, session_config=session_config) as c:
        yield c


def make_user(acct: str = "alice@example.social", admin: bool = False) -> dict:
    username, instance = acct.split("@")
    account = mastodon.RemoteAccount(
        remote_id=str(abs(hash(acct)) % 10**8),
        username=username,
        display_name=username.title(),
        avatar_url="",
        profile_url=f"https://{instance}/@{username}",
        created_at="2020-01-01T00:00:00Z",
    )
    with db.connect() as conn:
        user = services.upsert_user(conn, instance, account)
        if admin:
            user = services.set_admin(conn, acct, True)
            user = services.get_user(conn, user["id"])
    return user


def login_as(client: TestClient, user: dict) -> None:
    client.set_session_data({"user_id": user["id"]})


def csrf(client: TestClient, path: str = "/") -> str:
    resp = client.get(path)
    m = re.search(r'name="csrf-token" content="([^"]+)"', resp.text)
    return m.group(1) if m else client.cookies.get("csrftoken", "")


def png_bytes(color=(220, 60, 60, 255), size=(200, 160), fmt="PNG", shape="circle") -> bytes:
    im = Image.new("RGBA", (size[0] + 40, size[1] + 40), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if shape == "circle":
        d.ellipse((20, 20, 20 + size[0], 20 + size[1]), fill=color)
    else:
        d.rectangle((20, 20, 20 + size[0], 20 + size[1]), fill=color)
    buf = io.BytesIO()
    (im.convert("RGB") if fmt == "JPEG" else im).save(buf, fmt)
    return buf.getvalue()


def upload(client: TestClient, *files: tuple[str, bytes], url: str = "") -> dict:
    token = csrf(client, "/library?tab=mine")
    resp = client.post(
        "/api/stickers",
        files=[("files", (name, data, "image/png")) for name, data in files]
        or [("files", ("", b"", "application/octet-stream"))],
        data={"url": url} if url else None,
        # always multipart, like the browser form (an empty file part is ignored)
        headers={"x-csrftoken": token},
    )
    return resp.json()


def logout(client: TestClient) -> None:
    # set_session_data merges, so {} would keep the user logged in
    client.set_session_data({"user_id": None})
