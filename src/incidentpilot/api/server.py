"""Serves the API and stops it in good order (ADR-0063).

On SIGTERM uvicorn waits until every open connection is done, but a live event stream lasts as long
as its run. So the streams are told first: they end, and the browsers come back to the next release
with ``Last-Event-ID``. Then the app's own cleanup runs, which puts the demo shop back.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncGenerator, AsyncIterator

import uvicorn
from fastapi import FastAPI

DRAIN_S = 10
"""How long requests may take to finish once the server stops. The container gets longer."""


class ApiServer(uvicorn.Server):
    def __init__(self, app: FastAPI, config: uvicorn.Config) -> None:
        super().__init__(config)
        self._app = app

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._app.state.stopping.set()
        await super().shutdown(sockets)


def server(app: FastAPI, host: str, port: int) -> ApiServer:
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_config=None,  # uvicorn's lines go through our handler too
        access_log=False,  # the API writes its own line per request, without addresses
        timeout_graceful_shutdown=DRAIN_S,
    )
    return ApiServer(app, config)


def serve(app: FastAPI, host: str, port: int) -> None:
    """Serve until SIGINT or SIGTERM. Exits the process when the server cannot start."""
    with contextlib.suppress(KeyboardInterrupt):
        server(app, host, port).run()


async def until_stopping(
    stream: AsyncIterator[str], stopping: asyncio.Event
) -> AsyncGenerator[str, None]:
    """``stream``, ended early once ``stopping`` is set, even while it waits for its next item."""
    stop = asyncio.ensure_future(stopping.wait())
    item: asyncio.Future[str] | None = None
    try:
        while True:
            item = asyncio.ensure_future(anext(stream))
            await asyncio.wait({item, stop}, return_when=asyncio.FIRST_COMPLETED)
            if not item.done():
                return
            try:
                text = item.result()
            except StopAsyncIteration:
                return
            yield text
    finally:
        for left in (stop, item):
            if left is not None and not left.done():
                left.cancel()
                await asyncio.gather(left, return_exceptions=True)
