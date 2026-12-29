"""The daily clean-up, and which runs go first, on real Postgres (ADR-0069)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.memory import InMemoryRunQueue
from incidentpilot.adapters.postgres import PostgresStateStore, cleanup
from incidentpilot.adapters.postgres.accounts import PostgresAccountStore
from incidentpilot.adapters.postgres.tables import runs, sessions, step_results
from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import planning_graph
from incidentpilot.domain.run import Run

pytestmark = pytest.mark.integration
NOW = datetime.now(UTC)


async def _run(engine: AsyncEngine, status: str, days_old: int) -> UUID:
    run_id, at = uuid4(), NOW - timedelta(days=days_old)
    async with engine.begin() as db:
        await db.execute(insert(runs).values(id=run_id, status=status, document={}, updated_at=at))
        await db.execute(
            insert(step_results).values(key=f"{run_id}:logs:a", result={}, created_at=at)
        )
    return run_id


async def _left(engine: AsyncEngine) -> tuple[set[UUID], set[UUID]]:
    async with engine.connect() as db:
        held = set(await db.scalars(select(runs.c.id)))
        keys = await db.scalars(select(step_results.c.key))
        return held, {UUID(key.split(":")[0]) for key in keys}


async def test_only_what_nothing_reads_any_more_is_deleted(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cleanup, "RUNS_AT_ONCE", 2)
    people = PostgresAccountStore(engine)
    ada = Account(id=uuid4(), email="ada@example.org")
    for token, days in (("open", 1), ("ended", -1)):
        until = NOW + timedelta(days=days)
        await people.open_session(ada, token, opened_at=NOW, expires_at=until)
    old = [await _run(engine, "succeeded", 40) for _ in range(3)]
    hers = await _run(engine, "succeeded", 40)
    await people.add_run(ada.id, StartedRun(run_id=hers, preset="p", started_at=NOW))
    waiting = await _run(engine, "waiting_approval", 40)
    recent = await _run(engine, "failed", 5)
    gone = await _run(engine, "succeeded", 1)
    async with engine.begin() as db:
        await db.execute(runs.delete().where(runs.c.id == gone))

    await cleanup.clean_up(engine, NOW)  # as it is out of the box: no run is deleted
    kept = {*old, hers, waiting, recent}
    assert await _left(engine) == (kept, kept)
    async with engine.connect() as db:
        assert list(await db.scalars(select(sessions.c.token_hash))) == ["open"]

    await cleanup.clean_up(engine, NOW, keep_runs_days=30)
    kept = {hers, waiting, recent}
    assert await _left(engine) == (kept, kept)


async def test_a_critical_alert_is_dispatched_as_urgent(engine: AsyncEngine) -> None:
    store, queue = PostgresStateStore(engine), InMemoryRunQueue()
    made = {}
    for severity in (Severity.WARNING, Severity.CRITICAL):
        alert = Alert(name="A", service="s", severity=severity, starts_at=NOW)
        run = Run.create(planning_graph(alert), created_at=NOW)
        await store.save_for_dispatch(run)
        made[severity] = run.id
    async with engine.begin() as db:  # a process that stopped before it could queue them
        await db.execute(update(runs).values(dispatch_pending=True))
    await store.dispatch(queue)
    assert list(queue.urgent) == [made[Severity.CRITICAL]]
    assert list(queue.pending) == [made[Severity.WARNING]]
