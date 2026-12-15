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

Cost: each reply's token usage (`usage`, or `usageMetadata` in the generateContent
shape) is kept with the call, priced at `settings.gemini_price_*`, for the admin
dashboard. A reply without usage is priced from the image size asked for.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import threading
from dataclasses import dataclass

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
# Output tokens per image at each size, from Google's price list (Dec 2026). Used only
# to estimate a call whose reply carried no usage.
IMAGE_TOKENS = {"1K": 1120, "2K": 1680, "4K": 3780}
INPUT_TOKENS_GUESS = 1120 + 200  # one photo plus the instructions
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


@dataclass(frozen=True)
class Usage:
    """Tokens the model reported for one call."""

    input: int = 0
    output: int = 0
    thought: int = 0


class ExtractError(Exception):
    """User-facing reason a cut-out failed. `billed`: the model answered (it counts)."""

    def __init__(self, message: str, billed: bool = False, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.billed = billed
        self.usage = usage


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


def requested_size() -> str:
    """The image size asked of the model ("" sends none: the model's default, 1K)."""
    size = settings.gemini_image_size.upper()
    return size if size in IMAGE_SIZES else ""


def request_body(photo: bytes, mime: str, what: str) -> dict:
    image_size = requested_size()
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
                **({"image_size": image_size} if image_size else {}),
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


def _count(usage: dict, *names: str) -> int | None:
    for name in names:
        value = usage.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def usage_from_reply(reply: object) -> Usage | None:
    """Token usage from an Interactions reply (`usage`) or a generateContent one."""
    if not isinstance(reply, dict):
        return None
    usage = reply.get("usage") or reply.get("usage_metadata") or reply.get("usageMetadata")
    if not isinstance(usage, dict):
        return None
    tokens_in = _count(
        usage, "total_input_tokens", "input_tokens", "promptTokenCount", "prompt_token_count"
    )
    tokens_out = _count(
        usage,
        "total_output_tokens",
        "output_tokens",
        "candidatesTokenCount",
        "candidates_token_count",
    )
    if tokens_in is None and tokens_out is None:
        return None
    thought = _count(usage, "total_thought_tokens", "thoughtsTokenCount", "thoughts_token_count")
    return Usage(tokens_in or 0, tokens_out or 0, thought or 0)


def estimate_cost(usage: Usage | None, image_size: str) -> tuple[float, bool]:
    """USD for one call on the site's key, and whether it was guessed (no usage sent).

    Output tokens are priced as image output: the answer is an image, any text in it is
    a few tokens. Thinking is priced as text output.
    """
    per = 1_000_000
    if usage is not None and usage.output:
        cost = (
            usage.input * settings.gemini_price_input
            + usage.output * settings.gemini_price_image
            + usage.thought * settings.gemini_price_text
        ) / per
        return round(cost, 6), False
    tokens_out = IMAGE_TOKENS.get(image_size, IMAGE_TOKENS["2K"])
    cost = (
        INPUT_TOKENS_GUESS * settings.gemini_price_input + tokens_out * settings.gemini_price_image
    ) / per
    return round(cost, 6), True


def _error_status(body: bytes) -> str:
    try:
        err = json.loads(body).get("error", {})
        return f"{err.get('status', '')} {err.get('message', '')}".lower()
    except (ValueError, AttributeError):
        return ""


def call_model(
    photo: bytes, mime: str, what: str, api_key: str, own_key: bool, admin: bool = False
) -> tuple[bytes, Usage | None]:
    """Ask the model for the cut-out: the PNG bytes it returned (not yet normalised) and
    the tokens it reported. A billed ExtractError carries the usage too.

    Admins don't take one of the in-flight slots: they are never turned away as busy.
    """
    slot = not admin
    if slot and not _slots.acquire(blocking=False):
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
        if slot:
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
    usage = usage_from_reply(payload)
    try:
        return image_from_reply(payload), usage
    except ExtractError as exc:
        exc.usage = usage
        raise


def has_transparency(png: bytes) -> bool:
    """Whether a normalised PNG has any see-through pixels (a cut-out should)."""
    with Image.open(io.BytesIO(png)) as im:
        return im.mode == "RGBA" and im.getchannel("A").getextrema()[0] < 250
