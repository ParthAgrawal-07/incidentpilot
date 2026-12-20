"""The audit log on real Postgres (ADR-0048)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.audit import PostgresAuditLog
from incidentpilot.domain.audit import AuditEvent, Outcome

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


async def test_events_are_kept_and_read_newest_first(engine: AsyncEngine) -> None:
    log = PostgresAuditLog(engine)
    for minute, (actor, action) in enumerate(
        [("ada", "runs:start"), ("bob", "runs:start"), ("ada", "fixes:approve")]
    ):
        await log.record(
            AuditEvent(
                at=NOW + timedelta(minutes=minute),
                actor=actor,
                role="approver",
                team="platform",
                action=action,
                target=f"run:{minute}",
                outcome=Outcome.ALLOWED,
            )
        )
    newest = await log.recent(10)
    assert [e.target for e in newest][:3] == ["run:2", "run:1", "run:0"]
    assert [e.target for e in await log.recent(10, actor="ada")][:2] == ["run:2", "run:0"]
    assert [e.actor for e in await log.recent(10, action="fixes:approve")][:1] == ["ada"]
    assert newest[0].team == "platform"
    assert newest[0].outcome is Outcome.ALLOWED
    assert len(await log.recent(1)) == 1
