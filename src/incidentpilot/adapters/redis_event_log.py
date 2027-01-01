"""RunEventLog on Redis streams: workers append, any API process reads (IP-22, ADR-0024).

One stream per run, ``incidentpilot:events:<run id>``, capped at ``max_events`` entries
and expiring ``ttl_s`` after its last event. Entry ids are Redis stream ids.
"""

from __future__ import annotations

import logging
import math
from typing import Any, cast
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from redis.asyncio import Redis

from incidentpilot.adapters.event_ids import unsigned_component
from incidentpilot.domain.events import RunEvent
from incidentpilot.domain.ports.event_log import LoggedEvent

logger = logging.getLogger(__name__)

PREFIX = "incidentpilot:events:"
_EVENT: TypeAdapter[RunEvent] = TypeAdapter(RunEvent)


class RedisRunEventLog:
    """Appends with XADD (trimmed, with a TTL) and reads with XREAD, blocking while it waits."""

    def __init__(
        self, redis: Redis, *, max_events: int = 2000, ttl_s: float = 7 * 24 * 3600
    ) -> None:
        self._redis = redis
        self._max_events = max_events
        self._ttl_ms = int(ttl_s * 1000)

    async def publish(self, event: RunEvent) -> None:
        key = PREFIX + str(event.run_id)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.xadd(
                key,
                {"event": event.model_dump_json()},
                maxlen=self._max_events,
                # Exact: an approximate trim only drops whole stream nodes (100 entries by
                # default), so a short run would never be trimmed at all.
                approximate=False,
            )
            pipe.pexpire(key, self._ttl_ms)
            await pipe.execute()

    async def read(
        self, run_id: UUID, after: str | None = None, *, wait_s: float = 0.0
    ) -> list[LoggedEvent]:
        key = PREFIX + str(run_id)
        start = after if after and _is_stream_id(after) else "0-0"
        block = math.ceil(wait_s * 1000) if wait_s > 0 else None  # Redis BLOCK 0 waits forever
        reply = cast(
            "list[tuple[Any, list[tuple[Any, dict[Any, Any]]]]] | None",
            await self._redis.xread({key: start}, count=500, block=block),
        )
        found: list[LoggedEvent] = []
        for _stream, entries in reply or []:
            for entry_id, fields in entries:
                ident = _text(entry_id)
                raw = fields.get(b"event", fields.get("event"))
                try:
                    found.append(LoggedEvent(ident, _EVENT.validate_json(_text(raw))))
                except (ValidationError, TypeError):
                    logger.warning("skipping unreadable event %s of run %s", ident, run_id)
        return found


def _text(value: object) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _is_stream_id(value: str) -> bool:
    ms, sep, seq = value.partition("-")
    return unsigned_component(ms) is not None and (not sep or unsigned_component(seq) is not None)
