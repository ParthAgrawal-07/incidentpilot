"""The audit log on real Postgres (ADR-0048)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.audit import PostgresAuditLog
from incidentpilot.domain.audit import AuditEvent, Outcome
from incidentpilot.domain.paging import Mark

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


async def test_pages_join_up_even_when_events_share_a_time(engine: AsyncEngine) -> None:
    log = PostgresAuditLog(engine)
    at = NOW + timedelta(days=1)
    for n in range(7):
        event = AuditEvent(
            at=at, actor="pager", action="runs:start", target=str(n), outcome=Outcome.ALLOWED
        )
        await log.record(event)
    seen: list[str | None] = []
    before: Mark | None = None
    while page := await log.recent(3, actor="pager", before=before):
        seen += [e.target for e in page]
        before = Mark(page[-1].at, page[-1].id)
    assert sorted(seen, key=str) == [str(n) for n in range(7)]


def _start(n: int) -> AuditEvent:
    return AuditEvent(
        at=NOW + timedelta(days=2, microseconds=n),
        actor="ada",
        action="runs:start",
        target=f"run:{n}",
        outcome=Outcome.ALLOWED,
        detail='quotes " and ünïcode',
    )


async def _with_no_trigger(engine: AsyncEngine, change: str) -> None:
    """What someone who owns the table could do."""
    async with engine.begin() as db:
        await db.execute(text("alter table audit_events disable trigger only_grow"))
        await db.execute(text(change))
        await db.execute(text("alter table audit_events enable trigger only_grow"))


@pytest.mark.parametrize(
    "change",
    [
        "update audit_events set actor = 'eve'",
        "delete from audit_events",
        "truncate audit_events",
    ],
)
async def test_the_database_refuses_to_change_or_delete_events(
    engine: AsyncEngine, change: str
) -> None:
    await PostgresAuditLog(engine).record(_start(0))
    with pytest.raises(DBAPIError, match="the audit log only grows"):
        async with engine.begin() as db:
            await db.execute(text(change))
    assert len(await PostgresAuditLog(engine).recent(1)) == 1


async def test_events_written_at_once_still_make_one_chain(engine: AsyncEngine) -> None:
    log = PostgresAuditLog(engine)
    before = (await log.check()).last.number
    await asyncio.gather(*(log.record(_start(n)) for n in range(20)))
    check = await log.check()
    assert check.broken_at is None
    assert check.last.number == before + 20


@pytest.mark.parametrize(
    "change", ["update audit_events set actor = 'eve'", "delete from audit_events"]
)
async def test_the_check_finds_a_changed_and_a_missing_event(
    engine: AsyncEngine, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("incidentpilot.adapters.postgres.audit.READ_AT_ONCE", 2)
    log = PostgresAuditLog(engine)
    await _with_no_trigger(engine, "delete from audit_events")  # a log of its own
    for n in range(5):
        await log.record(_start(n))
    assert (await log.check()).last.number == 5
    await _with_no_trigger(engine, f"{change} where number = 3")
    check = await log.check()
    assert (check.last.number, check.broken_at) == (2, 3)
    await _with_no_trigger(engine, "delete from audit_events")
