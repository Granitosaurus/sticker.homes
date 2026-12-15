"""Cut a subject out of a photo with Google's Gemini image model ("Nano Banana").

The user uploads a still (a movie frame, a photo) and says in a few words what to
cut out; the model returns that subject on a transparent background. The result
goes back to the browser for a look, and only becomes a sticker when the user
saves it (an ordinary upload: `storage.normalise` and `services.ingest`).

Keys: the site's own key comes from `HOMES_GEMINI_API_KEY` and is limited per user
and site-wide (services.start_extraction). A user can bring their own key instead:
it lives in their browser, comes with each request in a header, is used for that
one call and is never stored, logged or echoed back.

API: the Interactions API of the Gemini Developer API (generativelanguage.googleapis.com),
model `gemini-nano-banana-3` by default, with an image response format of
`background: transparent`, `mime_type: image/png`. Parsing the answer is lenient: it
takes the last base64 image anywhere in the reply, so the generateContent shape
(`inline_data`) works too.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import threading

import httpx
from PIL import Image

from . import outbound
from .config import settings

log = logging.getLogger("sticker_homes.extract")

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
PROMPT_MAX = 300
KEY_MAX = 200
# Image models think for a while before the first byte of the answer comes back.
DEADLINE_SECONDS = 150.0
READ_TIMEOUT_SECONDS = 140.0
MAX_REPLY_BYTES = 60 * 1024 * 1024  # base64 of a 4K PNG, with room to spare
IMAGE_SIZES = ("1K", "2K", "4K")
# Calls in flight at once, site-wide. Each holds a worker thread for up to a minute or two.
_slots = threading.BoundedSemaphore(3)

INSTRUCTIONS = (
    "Cut this out of the attached photo: {what}\n\n"
    "Return only that subject, isolated on a fully transparent background, as a clean "
    "die-cut sticker cut-out. Unless the description above asks for a different style, "
    "keep its look, colours, pose and proportions faithful to the photo. Do not add "
    "text, a frame, a border, an outline, a shadow or any background. If a small part "
    "of the subject is hidden or cut off by the edge of the photo, complete it naturally."
)


class ExtractError(Exception):
    """User-facing reason a cut-out failed. `billed`: the model answered (it counts)."""

    def __init__(self, message: str, billed: bool = False) -> None:
        super().__init__(message)
        self.billed = billed


class Busy(ExtractError):
    pass


def clean_prompt(value: object) -> str:
    text = value if isinstance(value, str) else ""
    text = "".join(c for c in text if c.isprintable() or c == " ")
    return " ".join(text.split())[:PROMPT_MAX]


def clean_key(value: object) -> str:
    """A user's API key from a request header: printable ASCII without spaces, or ''."""
    key = value.strip() if isinstance(value, str) else ""
    if not key or len(key) > KEY_MAX or not all(33 <= ord(c) < 127 for c in key):
        return ""
    return key


def request_body(photo: bytes, mime: str, what: str) -> dict:
    image_size = settings.gemini_image_size.upper()
    return {
        "model": settings.gemini_model,
        "input": [
            {"type": "image", "mime_type": mime, "data": base64.b64encode(photo).decode()},
            {"type": "text", "text": INSTRUCTIONS.format(what=what)},
        ],
        "response_format": [
            {
                "type": "image",
                "mime_type": "image/png",
                "background": "transparent",
                **({"image_size": image_size} if image_size in IMAGE_SIZES else {}),
            }
        ],
    }


def _images_and_text(node: object, images: list[str], texts: list[str]) -> None:
    """Collect base64 images and text from any reply shape, in document order."""
    if isinstance(node, dict):
        inline = node.get("inline_data") or node.get("inlineData")
        if isinstance(inline, dict) and isinstance(inline.get("data"), str):
            images.append(inline["data"])
        elif node.get("type") == "image" and isinstance(node.get("data"), str):
            images.append(node["data"])
        elif node.get("type") == "text" and isinstance(node.get("text"), str):
            texts.append(node["text"])
        elif isinstance(node.get("text"), str) and not node.get("thought"):
            texts.append(node["text"])
        for key, value in node.items():
            if key not in ("inline_data", "inlineData", "data", "text"):
                _images_and_text(value, images, texts)
    elif isinstance(node, list):
        for item in node:
            _images_and_text(item, images, texts)


def _answer_parts(reply: object) -> object:
    """The model's own output in a reply, never the input it may echo back."""
    if not isinstance(reply, dict):
        return reply
    steps = reply.get("steps")
    if isinstance(steps, list) and steps:
        model = [s for s in steps if isinstance(s, dict) and s.get("type") == "model_output"]
        return model or steps
    for key in ("outputs", "candidates"):
        if isinstance(reply.get(key), list):
            return reply[key]
    if isinstance(reply.get("output_image"), dict):
        return reply["output_image"] | {"type": "image"}
    return {k: v for k, v in reply.items() if k != "input"}


def image_from_reply(reply: object) -> bytes:
    images: list[str] = []
    texts: list[str] = []
    _images_and_text(_answer_parts(reply), images, texts)
    for data in reversed(images):  # the last image is the final answer
        try:
            return base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            continue
    said = " ".join(" ".join(texts).split())[:240]
    raise ExtractError(
        "The model didn't send back an image"
        + (f" (it said: “{said}”)" if said else "")
        + ". Try describing the subject differently.",
        billed=True,
    )


def _error_status(body: bytes) -> str:
    try:
        err = json.loads(body).get("error", {})
        return f"{err.get('status', '')} {err.get('message', '')}".lower()
    except (ValueError, AttributeError):
        return ""


def call_model(photo: bytes, mime: str, what: str, api_key: str, own_key: bool) -> bytes:
    """Ask the model for the cut-out; the PNG bytes it returned (not yet normalised)."""
    if not _slots.acquire(blocking=False):
        raise Busy("A few cut-outs are already running. Try again in a minute.")
    try:
        try:
            reply = outbound.request(
                "POST",
                API_URL,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=request_body(photo, mime, what),
                max_bytes=MAX_REPLY_BYTES,
                deadline=DEADLINE_SECONDS,
                read_timeout=READ_TIMEOUT_SECONDS,
            )
        except outbound.TooLarge as exc:
            raise ExtractError("The model's answer was too large.", billed=True) from exc
        except httpx.HTTPError as exc:
            # Our message, not exc's: never anything that could carry the request headers.
            log.warning("cut-out request failed: %s", type(exc).__name__)
            raise ExtractError("Couldn't reach the image model. Try again in a minute.") from exc
    finally:
        _slots.release()

    if reply.status != 200:
        detail = _error_status(reply.body)
        if not own_key:
            log.warning("cut-out on the site key: HTTP %d %s", reply.status, detail[:200])
        if reply.status in (401, 403) or "api_key" in detail or "api key" in detail:
            raise ExtractError(
                "That Gemini API key was refused. Check it, and that it's on a paid plan."
                if own_key
                else "Cut-outs aren't working right now (the site's key was refused)."
            )
        if reply.status == 429:
            raise ExtractError(
                "Your Gemini key is out of quota or rate limited right now."
                if own_key
                else "The image model is busy. Try again in a minute."
            )
        if reply.status == 400:
            raise ExtractError(
                "The image model refused that request. Try another photo or description."
            )
        raise ExtractError(f"The image model had a problem ({reply.status}). Try again.")

    try:
        payload = json.loads(reply.body)
    except ValueError as exc:
        raise ExtractError("The image model sent back something unreadable.", billed=True) from exc
    return image_from_reply(payload)


def has_transparency(png: bytes) -> bool:
    """Whether a normalised PNG has any see-through pixels (a cut-out should)."""
    with Image.open(io.BytesIO(png)) as im:
        return im.mode == "RGBA" and im.getchannel("A").getextrema()[0] < 250
