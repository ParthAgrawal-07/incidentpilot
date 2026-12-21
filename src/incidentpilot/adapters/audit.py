"""An audit log kept in this process (ADR-0048), for local mode and tests.

It keeps the newest ``max_events`` and also writes each event to the log, so a deployment
without Postgres still leaves a trail in its container logs.
"""

from __future__ import annotations

import logging
from collections import deque

from incidentpilot.domain.audit import AuditEvent

logger = logging.getLogger("incidentpilot.audit")


def log_event(event: AuditEvent) -> None:
    logger.info(
        "audit %s %s by %s on %s",
        event.action,
        event.outcome,
        event.actor,
        event.target or "-",
    )


class InMemoryAuditLog:
    def __init__(self, max_events: int = 10_000) -> None:
        self._events: deque[AuditEvent] = deque(maxlen=max_events)

    async def record(self, event: AuditEvent) -> None:
        self._events.append(event)
        log_event(event)

    async def recent(
        self, limit: int, *, actor: str | None = None, action: str | None = None
    ) -> list[AuditEvent]:
        found: list[AuditEvent] = []
        for event in reversed(self._events):
            if actor is not None and event.actor != actor:
                continue
            if action is not None and event.action != action:
                continue
            found.append(event)
            if len(found) >= limit:
                break
        return found
