"""Cut-outs from photos: the image model call is faked, everything around it is real."""

import base64
import io
import json

import httpx
import pytest
from conftest import csrf, login_as, make_user, png_bytes
from PIL import Image

from sticker_homes import db, extract, outbound, services
from sticker_homes.config import settings


def cutout_png(opaque: bool = False) -> bytes:
    """What the model sends back: a subject on a transparent (or white) background."""
    return png_bytes(color=(30, 120, 200, 255), size=(300, 220)) if not opaque else _white()


def _white() -> bytes:
    im = Image.new("RGBA", (300, 220), (255, 255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def photo_jpeg() -> bytes:
    im = Image.new("RGB", (640, 480), (90, 160, 90))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"  # Make: must not reach the model
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def interactions_reply(png: bytes | None, text: str = "", usage: dict | None = None) -> dict:
    content = []
    if text:
        content.append({"type": "text", "text": text})
    if png is not None:
        content.append(
            {"type": "image", "mime_type": "image/png", "data": base64.b64encode(png).decode()}
        )
    return {
        "id": "int_1",
        "input": [{"type": "image", "mime_type": "image/jpeg", "data": "aW5wdXQ="}],
        "steps": [
            {"type": "thought", "content": [{"type": "text", "text": "thinking"}]},
            {"type": "model_output", "content": content},
        ],
        **({"usage": usage} if usage else {}),
    }


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.status = 200
        self.reply: object = interactions_reply(cutout_png())
        self.raise_: Exception | None = None

    def __call__(self, method, url, **kw):
        self.calls.append({"method": method, "url": str(url), **kw})
        if self.raise_:
            raise self.raise_
        body = json.dumps(self.reply).encode()
        return outbound.Reply(self.status, httpx.Headers({}), body)


@pytest.fixture
def model(monkeypatch) -> FakeModel:
    fake = FakeModel()
    monkeypatch.setattr(outbound, "request", fake)
    monkeypatch.setattr(settings, "gemini_api_key", "site-key-123")
    monkeypatch.setattr(settings, "extract_per_day", 2)
    monkeypatch.setattr(settings, "extract_site_per_day", 3)
    monkeypatch.setattr(settings, "extract_byok", True)
    return fake


def cut(client, prompt="the green square", key: str | None = None, photo: bytes | None = None):
    headers = {"x-csrftoken": csrf(client, "/extract")}
    if key is not None:
        headers["x-gemini-key"] = key
    return client.post(
        "/api/extract",
        files=[("files", ("frame.jpg", photo or photo_jpeg(), "image/jpeg"))],
        data={"prompt": prompt},
        headers=headers,
    )


def counted(own_key: int = 0) -> int:
    with db.read() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM extractions WHERE own_key = ?", (own_key,)
        ).fetchone()["n"]


def test_cut_out_returns_a_transparent_png(client, model):
    login_as(client, make_user())
    r = cut(client)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-cutout-transparent"] == "1"
    assert r.headers["x-cutouts-left"] == "1"
    assert r.headers["cache-control"] == "no-store"
    im = Image.open(io.BytesIO(r.content))
    assert im.mode == "RGBA" and max(im.size) < 340  # trimmed to the subject, like any upload

    (call,) = model.calls
    assert call["url"] == extract.API_URL
    assert call["headers"]["x-goog-api-key"] == "site-key-123"
    body = call["json"]
    assert body["model"] == "gemini-nano-banana-3"
    fmt = body["response_format"][0]
    assert fmt == {
        "type": "image",
        "mime_type": "image/png",
        "background": "transparent",
        "image_size": "2K",
    }
    photo, text = body["input"]
    assert "the green square" in text["text"]
    sent = Image.open(io.BytesIO(base64.b64decode(photo["data"])))
    assert photo["mime_type"] == "image/jpeg" and sent.format == "JPEG"
    assert not sent.getexif()  # re-encoded: no camera metadata
    assert counted() == 1


def test_per_user_limit(client, model):
    login_as(client, make_user())
    assert cut(client).status_code == 200
    assert cut(client).status_code == 200
    r = cut(client)
    assert r.status_code == 429
    assert "2 free cut-outs" in r.json()["error"]
    assert len(model.calls) == 2


def test_site_wide_limit(client, model):
    for acct, n in (("a@x.social", 2), ("b@x.social", 1)):  # 3 = the site's limit
        login_as(client, make_user(acct))
        for _ in range(n):
            assert cut(client).status_code == 200
    login_as(client, make_user("c@x.social"))
    r = cut(client)
    assert r.status_code == 429
    assert "site's free cut-outs" in r.json()["error"]


def test_admins_have_no_limit(client, model):
    login_as(client, make_user(admin=True))
    for _ in range(4):  # past both the per-user (2) and the site-wide (3) limit
        r = cut(client)
        assert r.status_code == 200
        assert r.headers["x-cutouts-left"] == ""
    assert counted() == 4  # still recorded, so they're priced


def test_admin_calls_leave_the_site_allowance_to_everyone_else(client, model):
    login_as(client, make_user("root@example.social", admin=True))
    for _ in range(4):
        assert cut(client).status_code == 200
    login_as(client, make_user("bob@example.social"))
    r = cut(client)
    assert r.status_code == 200 and r.headers["x-cutouts-left"] == "1"


def test_admins_go_past_a_full_site_allowance(client, model):
    for name in ("a", "b"):
        login_as(client, make_user(f"{name}@example.social"))
        for _ in range(2 if name == "a" else 1):
            assert cut(client).status_code == 200
    login_as(client, make_user("c@example.social"))
    assert cut(client).status_code == 429  # the site's 3 are used up
    login_as(client, make_user("root@example.social", admin=True))
    assert cut(client).status_code == 200


def test_admins_are_never_busy(client, model):
    for _ in range(3):
        assert extract._slots.acquire(blocking=False)
    try:
        login_as(client, make_user())
        assert cut(client).status_code == 429
        login_as(client, make_user("root@example.social", admin=True))
        assert cut(client).status_code == 200
    finally:
        for _ in range(3):
            extract._slots.release()


def test_failed_call_is_not_counted(client, model):
    login_as(client, make_user())
    model.status = 503
    model.reply = {"error": {"status": "UNAVAILABLE", "message": "overloaded"}}
    r = cut(client)
    assert r.status_code == 502
    assert counted() == 0
    model.raise_ = httpx.ConnectError("boom")
    assert cut(client).status_code == 502
    assert counted() == 0


def test_answer_without_image_counts_and_says_why(client, model):
    login_as(client, make_user())
    model.reply = interactions_reply(None, text="I can't find a green square in this photo.")
    r = cut(client)
    assert r.status_code == 502
    assert "green square in this photo" in r.json()["error"]
    assert counted() == 1


def test_opaque_answer_is_flagged(client, model):
    login_as(client, make_user())
    model.reply = interactions_reply(cutout_png(opaque=True))
    r = cut(client)
    assert r.status_code == 200
    assert r.headers["x-cutout-transparent"] == "0"


def test_own_key_is_used_once_and_never_kept(client, model, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")  # no site key: own keys only
    login_as(client, make_user())
    own = "AIzaMyOwnKey_0123456789"
    for _ in range(3):  # past the daily limit: own keys don't count
        r = cut(client, key=own)
        assert r.status_code == 200, r.text
        assert own not in r.text and own not in str(r.headers)
    assert all(c["headers"]["x-goog-api-key"] == own for c in model.calls)
    assert counted(own_key=0) == 0 and counted(own_key=1) == 3
    db_bytes = b"".join(p.read_bytes() for p in settings.data_dir.glob("homes.sqlite3*"))
    assert own.encode() not in db_bytes


def test_refused_own_key(client, model):
    login_as(client, make_user())
    model.status = 400
    model.reply = {"error": {"status": "INVALID_ARGUMENT", "message": "API key not valid."}}
    r = cut(client, key="AIzaWrong")
    assert "key was refused" in r.json()["error"]


def test_bad_key_header_and_missing_input(client, model):
    login_as(client, make_user())
    assert cut(client, key="not a key").status_code == 400
    assert cut(client, prompt=" ").status_code == 400
    assert cut(client, photo=b"not an image").status_code == 400
    assert model.calls == []


def test_without_site_key_own_key_is_required(client, model, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    login_as(client, make_user())
    r = cut(client)
    assert r.status_code == 429
    assert "own Gemini API key" in r.json()["error"]


def test_feature_off_without_any_key(client, model, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "extract_byok", False)
    login_as(client, make_user())
    assert client.get("/extract").status_code == 404
    assert cut(client).status_code == 404
    assert "/extract" not in client.get("/library?tab=mine").text


def test_page_shows_what_is_left(client, model):
    assert "Log in to cut out" in client.get("/extract").text
    login_as(client, make_user())
    assert "2 of 2 free cut-outs left" in client.get("/extract").text
    assert 'href="/extract"' in client.get("/library?tab=mine").text


def test_cut_out_needs_login(client, model):
    r = client.post(
        "/api/extract",
        files=[("files", ("frame.jpg", photo_jpeg(), "image/jpeg"))],
        data={"prompt": "x"},
        headers={"x-csrftoken": csrf(client, "/extract")},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401)
    assert model.calls == []


def test_save_cut_out_as_sticker(client, model):
    login_as(client, make_user())
    png = cut(client).content
    token = csrf(client, "/extract")
    r = client.post(
        "/api/extract/save",
        files=[("files", ("cut-out.png", png, "image/png"))],
        data={"name": "Green square", "license": "bogus"},
        headers={"x-csrftoken": token},
    )
    assert r.status_code == 200, r.text
    s = r.json()["sticker"]
    assert r.json()["created"] and s["name"] == "Green square"
    with db.read() as conn:
        row = services.get_sticker(conn, s["id"])
    assert row["license"] == "arr" and row["status"] == "private"
    again = client.post(
        "/api/extract/save",
        files=[("files", ("cut-out.png", png, "image/png"))],
        data={"name": "Other", "license": "cc0"},
        headers={"x-csrftoken": token},
    )
    assert again.json()["created"] is False


@pytest.mark.parametrize(
    "reply",
    [
        # generateContent
        {"candidates": [{"content": {"parts": [{"inline_data": {"data": "QUJD"}}]}}]},
        {"candidates": [{"content": {"parts": [{"inlineData": {"data": "QUJD"}}]}}]},
        # Interactions convenience shape
        {"output_image": {"data": "QUJD"}, "input": [{"type": "image", "data": "eHl6"}]},
        # older Interactions shape
        {"outputs": [{"type": "text", "text": "here"}, {"type": "image", "data": "QUJD"}]},
    ],
)
def test_reply_shapes(reply):
    assert extract.image_from_reply(reply) == b"ABC"


def test_reply_never_returns_the_echoed_input():
    reply = {"input": [{"type": "image", "data": "eHl6"}], "steps": [{"type": "model_output"}]}
    with pytest.raises(extract.ExtractError) as exc:
        extract.image_from_reply(reply)
    assert exc.value.billed


# ------------------------------------------------------------------------- costs

USAGE = {"total_input_tokens": 1300, "total_output_tokens": 1680, "total_thought_tokens": 200}


def rows() -> list[dict]:
    with db.read() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM extractions ORDER BY id")]


def test_usage_is_priced_and_kept(client, model):
    model.reply = interactions_reply(cutout_png(), usage=USAGE)
    login_as(client, make_user())
    assert cut(client).status_code == 200
    [row] = rows()
    assert (row["input_tokens"], row["output_tokens"], row["thought_tokens"]) == (1300, 1680, 200)
    assert row["image_size"] == "2K" and row["model"] == "gemini-nano-banana-3"
    # 1300 x $1.50 + 1680 x $30 + 200 x $7.50, per 1M tokens
    assert row["cost_usd"] == pytest.approx(0.05385)
    assert row["cost_estimated"] == 0


def test_without_usage_the_cost_comes_from_the_size(client, model, monkeypatch):
    monkeypatch.setattr(settings, "gemini_image_size", "4K")
    login_as(client, make_user())
    assert cut(client).status_code == 200
    [row] = rows()
    assert row["input_tokens"] is None and row["cost_estimated"] == 1
    assert row["cost_usd"] == pytest.approx((1320 * 1.50 + 3780 * 30.0) / 1e6)


def test_prices_come_from_settings(client, model, monkeypatch):
    monkeypatch.setattr(settings, "gemini_price_image", 60.0)
    model.reply = interactions_reply(cutout_png(), usage={"total_output_tokens": 1000})
    login_as(client, make_user())
    cut(client)
    assert rows()[0]["cost_usd"] == pytest.approx(0.06)


def test_answer_without_image_is_still_priced(client, model):
    model.reply = interactions_reply(None, "No.", usage=USAGE)
    login_as(client, make_user())
    assert cut(client).status_code == 502
    [row] = rows()
    assert row["status"] == "empty" and row["output_tokens"] == 1680 and row["cost_usd"] > 0


def test_generate_content_usage_shape():
    reply = {"usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 20}}
    assert extract.usage_from_reply(reply) == extract.Usage(10, 20, 0)
    assert extract.usage_from_reply({"usage": {"total_output_tokens": "x"}}) is None


def test_admin_dashboard_shows_costs(client, model):
    model.reply = interactions_reply(cutout_png(), usage=USAGE)
    alice = make_user()
    login_as(client, alice)
    assert cut(client).status_code == 200
    r = cut(client, key="my-own-key-abc")  # on her own key: not on the site's bill
    assert r.status_code == 200, r.text
    login_as(client, make_user("root@example.social", admin=True))
    page = client.get("/admin").text
    assert "Cut-out costs" in page
    assert "$0.05" in page and "1 cut-out" in page
    assert f"@{alice['acct']}" in page
    assert "1 more this month on people's own keys" in page
    with db.read() as conn:
        costs = services.extract_costs(conn)
    assert [t["calls"] for t in costs["totals"]] == [1, 1, 1, 1]


def test_admin_dashboard_hides_costs_without_site_key(client, model, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    login_as(client, make_user(admin=True))
    assert "Cut-out costs" not in client.get("/admin").text
