"""Brotli (or gzip) for answers worth shrinking (ADR-0054).

Reports carry their evidence as JSON and shrink to a fraction. Only whole answers are compressed:
the live event stream is sent piece by piece and must reach the page at once, so it is passed on
as it is.
"""

from __future__ import annotations

import gzip

import brotli
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MIN_BYTES = 1000
"""Below this a smaller answer saves no packet."""
BIG_BYTES = 256 * 1024
"""From here on it is done in a thread, so other requests do not wait."""
BROTLI_QUALITY = 5
GZIP_LEVEL = 6
TYPES = ("application/json", "application/problem+json", "text/", "application/javascript")


def accepted(header: str) -> str | None:
    """The best encoding the caller takes: br, gzip or None."""
    offered: dict[str, float] = {}
    for part in header.lower().split(","):
        name, _, parameters = part.partition(";")
        weight = parameters.strip().removeprefix("q=")
        try:
            offered[name.strip()] = float(weight) if weight else 1.0
        except ValueError:
            offered[name.strip()] = 0.0
    anything = offered.get("*", 0.0)
    return next((name for name in ("br", "gzip") if offered.get(name, anything) > 0), None)


def compress(encoding: str, body: bytes) -> bytes:
    if encoding == "br":
        shrunk: bytes = brotli.compress(body, quality=BROTLI_QUALITY)
        return shrunk
    return gzip.compress(body, GZIP_LEVEL, mtime=0)


class CompressionMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        encoding = accepted(Headers(scope=scope).get("accept-encoding", ""))
        await self._app(scope, receive, _Answer(send, encoding))


class _Answer:
    """Holds the start of an answer back until it is known whether its body comes in one piece."""

    def __init__(self, send: Send, encoding: str | None) -> None:
        self._send = send
        self._encoding = encoding
        self._start: Message | None = None

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self._start = message
            return
        start, self._start = self._start, None
        if start is not None:
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                message = await self._shrink(start, message)
            await self._send(start)
        await self._send(message)

    async def _shrink(self, start: Message, message: Message) -> Message:
        body: bytes = message.get("body", b"")
        headers = MutableHeaders(raw=start["headers"])
        kind = headers.get("content-type", "")
        if (
            len(body) < MIN_BYTES
            or not kind.startswith(TYPES)
            or kind.startswith("text/event-stream")
            or "content-encoding" in headers
        ):
            return message
        headers.add_vary_header("Accept-Encoding")
        start["headers"] = headers.raw
        if self._encoding is None:
            return message
        if len(body) < BIG_BYTES:
            shrunk = compress(self._encoding, body)
        else:
            shrunk = await run_in_threadpool(compress, self._encoding, body)
        headers["Content-Encoding"] = self._encoding
        headers["Content-Length"] = str(len(shrunk))
        start["headers"] = headers.raw
        return {**message, "body": shrunk}
