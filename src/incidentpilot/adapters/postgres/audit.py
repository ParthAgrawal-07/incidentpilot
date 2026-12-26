"""AuditLog on Postgres (ADR-0048): append-only rows, read newest first."""

from __future__ import annotations

from sqlalchemy import insert, select, tuple_
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.audit import log_event
from incidentpilot.adapters.postgres.tables import audit_events
from incidentpilot.domain.audit import AuditEvent
from incidentpilot.domain.paging import Mark


class PostgresAuditLog:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record(self, event: AuditEvent) -> None:
        async with self._engine.begin() as db:
            await db.execute(insert(audit_events).values(**event.model_dump(mode="python")))
        log_event(event)

    async def recent(
        self,
        limit: int,
        *,
        actor: str | None = None,
        action: str | None = None,
        before: Mark | None = None,
    ) -> list[AuditEvent]:
        newest = (audit_events.c.at.desc(), audit_events.c.id.desc())
        query = select(audit_events).order_by(*newest).limit(limit)
        if before is not None:
            query = query.where(tuple_(audit_events.c.at, audit_events.c.id) < before)
        if actor is not None:
            query = query.where(audit_events.c.actor == actor)
        if action is not None:
            query = query.where(audit_events.c.action == action)
        async with self._engine.begin() as db:
            rows = (await db.execute(query)).mappings().all()
        return [AuditEvent.model_validate(dict(row)) for row in rows]
