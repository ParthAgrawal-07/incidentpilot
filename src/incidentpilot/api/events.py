"""Server-sent events for one run (IP-22): replay what happened so far, then follow it live.

The stream ends with an ``end`` event once the run has ended and nothing is left to send (a
run that waits for a decision on its fix has not ended). While nothing happens it sends a
comment line every ``wait_s`` seconds so proxies keep the connection open. A client that
reconnects sends ``Last-Event-ID`` and gets only what it missed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing, contextmanager
from uuid import UUID

from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from incidentpilot.api.problems import ProblemError
from incidentpilot.domain.ports.event_log import LoggedEvent, RunEventLog
from incidentpilot.domain.run import RunStatus

ENDED = frozenset({RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.PARTIAL})
_ENDING = frozenset({"run_finished", "fix_decided"})
RETRY_MS = 3000

Status = Callable[[UUID], Awaitable[RunStatus]]
Disconnected = Callable[[], Awaitable[bool]]


MOST_STREAMS = 200
"""Live streams one process keeps open. Each holds a connection to Redis while it waits."""


class StreamCount:
    """How many live streams this process has open, and whether it takes another (ADR-0065)."""

    def __init__(self, most: int) -> None:
        self._most = most
        self.open = 0

    @property
    def full(self) -> bool:
        return self.open >= self._most

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Reserve before any response I/O and release even on disconnect."""
        if self.full:
            raise ProblemError(
                503,
                "too-many-streams",
                "Too many people are watching live",
                "read the run and its report instead",
                headers={"Retry-After": "60"},
            )
        self.open += 1
        try:
            yield
        finally:
            self.open -= 1


class EventStreamResponse(StreamingResponse):
    """Acquire a stream slot atomically before sending response headers."""

    def __init__(self, stream: AsyncGenerator[str, None], streams: StreamCount) -> None:
        self._stream = stream
        self._streams = streams
        super().__init__(
            stream,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Route handlers can return several responses before any iterator begins. Count at
        # ASGI response entry instead, so the capacity check cannot race the reservation.
        with self._streams.slot():
            async with aclosing(self._stream):
                await super().__call__(scope, receive, send)


def sse_event(logged: LoggedEvent) -> str:
    """One event in the text/event-stream format: id, event name and JSON data."""
    data = logged.event.model_dump_json()
    return f"id: {logged.id}\nevent: {logged.event.kind}\ndata: {data}\n\n"


async def run_events(
    log: RunEventLog,
    run_id: UUID,
    status: Status,
    *,
    last_event_id: str | None = None,
    wait_s: float = 15.0,
    disconnected: Disconnected | None = None,
) -> AsyncIterator[str]:
    """The run's events as server-sent events, until the run ends or the client leaves."""
    after = last_event_id
    yield f"retry: {RETRY_MS}\n\n"
    while True:
        batch = await log.read(run_id, after, wait_s=wait_s)
        for logged in batch:
            yield sse_event(logged)
            after = logged.id
        if not batch or any(logged.event.kind in _ENDING for logged in batch):
            current = await status(run_id)
            if current in ENDED:
                yield f"event: end\ndata: {json.dumps({'status': current.value})}\n\n"
                return
        if not batch:
            yield ": keep-alive\n\n"
        if disconnected is not None and await disconnected():
            return
