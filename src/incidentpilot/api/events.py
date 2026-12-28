"""Server-sent events for one run (IP-22): replay what happened so far, then follow it live.

The stream ends with an ``end`` event once the run has ended and nothing is left to send (a
run that waits for a decision on its fix has not ended). While nothing happens it sends a
comment line every ``wait_s`` seconds so proxies keep the connection open. A client that
reconnects sends ``Last-Event-ID`` and gets only what it missed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import UUID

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

    async def counted(self, stream: AsyncIterator[str]) -> AsyncIterator[str]:
        """``stream``, counted from its first item until it ends or the client leaves."""
        self.open += 1
        try:
            async for text in stream:
                yield text
        finally:
            self.open -= 1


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
