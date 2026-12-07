"""Bounded HTTP requests to servers we don't trust (image URLs, Mastodon instances).

httpx's timeouts apply to each read, so a server that trickles its reply can
hold a request open for hours, and `resp.content` has no size limit. Here
every request has a total deadline and a byte cap, and compression is refused:
a small compressed body can expand far past the cap before it is counted.

Callers do their own address checks. Sync API; handlers run in worker threads.
"""

from __future__ import annotations

from dataclasses import dataclass

import anyio
import httpx


class OutboundError(httpx.HTTPError):
    """Too slow, too big, or encoded. An HTTPError, so callers handle it with the rest."""


class TooLarge(OutboundError):
    pass


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    headers: httpx.Headers
    body: bytes


def request(
    method: str,
    url: str | httpx.URL,
    *,
    max_bytes: int,
    deadline: float,
    headers: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    extensions: dict | None = None,
) -> Reply:
    """One request, no redirects. The body is only read from a 200 response."""

    async def go() -> Reply:
        with anyio.fail_after(deadline):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False
            ) as client:
                req = client.build_request(
                    method,
                    url,
                    headers={**(headers or {}), "Accept-Encoding": "identity"},
                    data=data,
                    extensions=extensions,
                )
                resp = await client.send(req, stream=True)
                try:
                    body = bytearray()
                    if resp.status_code == 200:
                        encoding = resp.headers.get("content-encoding", "").strip().lower()
                        if encoding not in ("", "identity"):
                            raise OutboundError("compressed response refused")
                        declared = resp.headers.get("content-length", "")
                        if declared.isdigit() and int(declared) > max_bytes:
                            raise TooLarge("response too large")
                        async for chunk in resp.aiter_raw():
                            body += chunk
                            if len(body) > max_bytes:
                                raise TooLarge("response too large")
                    return Reply(resp.status_code, resp.headers, bytes(body))
                finally:
                    await resp.aclose()

    try:
        return anyio.run(go)
    except TimeoutError as exc:
        raise OutboundError("the server took too long") from exc
