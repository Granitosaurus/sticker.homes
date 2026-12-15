"""Bounded HTTP requests to servers we don't trust (image URLs, login servers).

httpx's timeouts apply to each read, so a server that trickles its reply can
hold a request open for hours, and `resp.content` has no size limit. Here
every request has a total deadline and a byte cap, and compression is refused:
a small compressed body can expand far past the cap before it is counted.

`request` leaves address checks to the caller; `public_request` does them.
Sync API; handlers run in worker threads.
"""

from __future__ import annotations

import ipaddress
import socket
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
    json: object = None,
    extensions: dict | None = None,
    read_timeout: float = 10.0,
) -> Reply:
    """One request, no redirects. The body is only read from a 200/201 response.

    `read_timeout` is the longest wait for any one read, the response headers included:
    raise it for servers that think before they answer (image models).
    """

    async def go() -> Reply:
        with anyio.fail_after(deadline):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(read_timeout, connect=5.0), follow_redirects=False
            ) as client:
                req = client.build_request(
                    method,
                    url,
                    headers={**(headers or {}), "Accept-Encoding": "identity"},
                    data=data,
                    json=json,
                    extensions=extensions,
                )
                resp = await client.send(req, stream=True)
                try:
                    body = bytearray()
                    if resp.status_code in (200, 201):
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


def ascii_host(u: httpx.URL) -> str:
    """The host as it goes on the wire (punycode), for resolving and TLS.

    Not `u.host`: that is the Unicode form, which Python's resolver and ssl encode
    again by the older IDNA rules, turning faß.de into fass.de: another domain.
    """
    return u.raw_host.decode("ascii")


def public_ip(host: str, port: int) -> str:
    """One address of `host`, refusing it unless every address is on the public internet."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise OutboundError(f"Couldn't resolve {host}.") from exc
    addrs = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addrs or any(not a.is_global or a.is_multicast for a in addrs):
        raise OutboundError("That address isn't on the public internet.")
    v4 = [a for a in addrs if a.version == 4]
    return str((v4 or addrs)[0])


def public_request(
    method: str,
    url: str,
    *,
    max_bytes: int,
    deadline: float,
    headers: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
) -> Reply:
    """`request` for an https URL somebody else chose.

    The connection goes to the address that was checked (with the real Host and
    SNI), so a DNS answer can't change in between.
    """
    try:
        u = httpx.URL(url)
        host = ascii_host(u)
    except (httpx.InvalidURL, ValueError) as exc:
        raise OutboundError("not a URL") from exc
    if u.scheme != "https" or not host or u.port not in (None, 443) or u.userinfo:
        raise OutboundError("only plain https URLs are allowed")
    return request(
        method,
        u.copy_with(host=public_ip(host, 443)),
        headers={**(headers or {}), "Host": u.netloc.decode("ascii")},
        data=data,
        extensions={"sni_hostname": host},
        max_bytes=max_bytes,
        deadline=deadline,
    )
