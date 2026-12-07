"""outbound.request against a local server that misbehaves."""

import gzip
import socket
import threading
import time

import pytest

from sticker_homes import outbound


def serve(*parts: bytes, delay: float = 0.0) -> str:
    sock = socket.create_server(("127.0.0.1", 0))

    def run():
        conn, _ = sock.accept()
        with conn, sock:
            conn.recv(65536)
            try:
                for part in parts:
                    conn.sendall(part)
                    time.sleep(delay)
            except OSError:
                pass  # the client gave up

    threading.Thread(target=run, daemon=True).start()
    return f"http://127.0.0.1:{sock.getsockname()[1]}/"


OK = b"HTTP/1.1 200 OK\r\nConnection: close\r\n"


def get(url, **kwargs):
    return outbound.request("GET", url, **{"max_bytes": 1000, "deadline": 2.0, **kwargs})


def test_reads_a_plain_reply():
    reply = get(serve(OK + b"\r\nhello"))
    assert (reply.status, reply.body) == (200, b"hello")


def test_trickled_headers_hit_the_total_deadline():
    url = serve(OK, *[b"x-a: b\r\n"] * 50, delay=0.2)
    started = time.monotonic()
    with pytest.raises(outbound.OutboundError):
        get(url, deadline=1.0)
    assert time.monotonic() - started < 3


def test_trickled_body_hits_the_total_deadline():
    with pytest.raises(outbound.OutboundError):
        get(serve(OK + b"\r\n", *[b"a"] * 50, delay=0.2), deadline=1.0)


def test_oversize_and_compressed_replies_are_refused():
    with pytest.raises(outbound.TooLarge):
        get(serve(OK + b"\r\n" + b"a" * 5000))
    body = gzip.compress(b"a" * 100_000)
    with pytest.raises(outbound.OutboundError):
        get(serve(OK + b"Content-Encoding: gzip\r\n\r\n" + body))
