"""An audit log kept in this process (ADR-0048), for local mode and tests.

It keeps the newest ``max_events`` and also writes each event to the log, so a deployment
without Postgres still leaves a trail in its container logs.
"""

from __future__ import annotations

import logging
from collections import deque

from incidentpilot.domain.audit import AuditEvent, Seal
from incidentpilot.domain.paging import Mark

logger = logging.getLogger("incidentpilot.audit")


def log_event(event: AuditEvent, seal: Seal | None = None) -> None:
    """The seal in the log lines is a copy that someone who can change the database cannot reach."""
    logger.info(
        "audit %s %s by %s on %s%s",
        event.action,
        event.outcome,
        event.actor,
        event.target or "-",
        f", event {seal.number} sealed {seal.value}" if seal is not None else "",
    )


class InMemoryAuditLog:
    def __init__(self, max_events: int = 10_000) -> None:
        self._events: deque[AuditEvent] = deque(maxlen=max_events)

    async def record(self, event: AuditEvent) -> None:
        self._events.append(event)
        log_event(event)

    async def recent(
        self,
        limit: int,
        *,
        actor: str | None = None,
        action: str | None = None,
        before: Mark | None = None,
    ) -> list[AuditEvent]:
        found: list[AuditEvent] = []
        for event in self._older_than(before):
            if actor is not None and event.actor != actor:
                continue
            if action is not None and event.action != action:
                continue
            found.append(event)
            if len(found) >= limit:
                break
        return found

    def _older_than(self, before: Mark | None) -> list[AuditEvent]:
        """Newest first, in the order they were recorded."""
        events = list(reversed(self._events))
        if before is None:
            return events
        for index, event in enumerate(events):
            if event.id == before.id:
                return events[index + 1 :]
        return [event for event in events if event.at < before.at]  # it was dropped meanwhile
