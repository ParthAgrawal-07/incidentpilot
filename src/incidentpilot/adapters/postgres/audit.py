"""AuditLog on Postgres (ADR-0048): append-only rows, each sealed with the one before (ADR-0067)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, insert, select, tuple_
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.audit import log_event
from incidentpilot.adapters.postgres.tables import audit_events
from incidentpilot.domain.audit import (
    FIRST,
    AuditCheck,
    AuditEvent,
    Seal,
    check_seals,
    seal_after,
)
from incidentpilot.domain.paging import Mark

ONE_AT_A_TIME = 7_120_067
"""The advisory lock that writers take, so that each event follows the one before."""
READ_AT_ONCE = 1000
FIELDS = tuple(AuditEvent.model_fields)


def _event(row: Mapping[Any, Any]) -> AuditEvent:
    return AuditEvent.model_validate({name: row[name] for name in FIELDS})


class PostgresAuditLog:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record(self, event: AuditEvent) -> None:
        newest = (
            select(audit_events.c.number, audit_events.c.seal)
            .where(audit_events.c.number.is_not(None))
            .order_by(audit_events.c.number.desc())
            .limit(1)
        )
        async with self._engine.begin() as db:
            await db.execute(select(func.pg_advisory_xact_lock(ONE_AT_A_TIME)))
            row = (await db.execute(newest)).one_or_none()
            seal = seal_after(FIRST if row is None else Seal(row.number, row.seal), event)
            await db.execute(
                insert(audit_events).values(
                    **event.model_dump(mode="python"), number=seal.number, seal=seal.value
                )
            )
        log_event(event, seal)

    async def check(self) -> AuditCheck:
        """Read every sealed event, oldest first, and check its seal."""
        found = AuditCheck()
        while found.broken_at is None:
            query = (
                select(audit_events)
                .where(audit_events.c.number > found.last.number)
                .order_by(audit_events.c.number)
                .limit(READ_AT_ONCE)
            )
            async with self._engine.connect() as db:
                rows = (await db.execute(query)).mappings().all()
            if not rows:
                break
            found = check_seals(((Seal(r["number"], r["seal"]), _event(r)) for r in rows), found)
        return found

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
        return [_event(row) for row in rows]
