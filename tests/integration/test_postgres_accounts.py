"""Accounts on real Postgres (ADR-0038)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.accounts import PostgresAccountStore, change_plan
from incidentpilot.adapters.postgres.tables import accounts, runs, sessions
from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.paging import Mark
from incidentpilot.domain.plans import Plan

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


async def test_sessions_history_and_deletion(engine: AsyncEngine) -> None:
    store = PostgresAccountStore(engine)
    ada, bob = (Account(id=uuid4(), email=f"{n}@example.org") for n in ("ada", "bob"))
    for person, token in ((ada, "a1"), (ada, "a2"), (bob, "b")):
        until = NOW + timedelta(days=1)
        await store.open_session(person, token, opened_at=NOW, expires_at=until)
    assert await store.session_account("a1", NOW) == ada
    assert await store.session_account("a1", NOW + timedelta(days=2)) is None
    assert await store.session_account("nope", NOW) is None
    await store.set_two_factor(ada.id, True)
    protected = await store.session_account("a1", NOW)
    assert protected == ada.model_copy(update={"two_factor": True})
    assert await store.session_account("b", NOW) == bob
    await store.set_two_factor(ada.id, False)
    await store.close_session("a1")
    assert await store.session_account("a1", NOW) is None

    first, second, others = uuid4(), uuid4(), uuid4()
    async with engine.begin() as db:
        for run_id in (first, second, others):
            await db.execute(runs.insert().values(id=run_id, status="succeeded", document={}))
    for minute, run_id in enumerate((first, second)):
        started = StartedRun(run_id=run_id, preset="p", started_at=NOW + timedelta(minutes=minute))
        await store.add_run(ada.id, started)
        await store.add_run(ada.id, started)  # told twice, listed once
    await store.add_run(bob.id, StartedRun(run_id=others, preset="p", started_at=NOW))
    assert [run.run_id for run in await store.runs(ada.id, 10)] == [second, first]
    (newest,) = await store.runs(ada.id, 1)
    older = await store.runs(ada.id, 10, Mark(newest.started_at, newest.run_id))
    assert [run.run_id for run in older] == [first]

    assert await store.hide_runs(ada.id, [second], NOW)
    assert not await store.hide_runs(ada.id, [others], NOW)  # someone else's
    assert [run.run_id for run in await store.runs(ada.id, 10)] == [first]
    assert [run.run_id for run in await store.runs(bob.id, 10)] == [others]
    assert await store.hide_runs(ada.id, [second], None)
    assert [run.run_id for run in await store.runs(ada.id, 10)] == [second, first]
    assert await store.hide_runs(ada.id, [first, second, others], NOW)
    assert await store.runs(ada.id, 10) == []
    assert [run.run_id for run in await store.runs(bob.id, 10)] == [others]
    assert await store.hide_runs(ada.id, [first, second], None)
    assert len(await store.runs(ada.id, 10, preset="p")) == 2
    assert await store.runs(ada.id, 10, preset="q") == []
    assert await store.hide_runs(ada.id, [second], NOW)  # hidden runs go with the account too

    assert await store.has_run(ada.id, second)  # hidden, and still hers
    assert not await store.has_run(ada.id, others)
    assert not await store.has_run(ada.id, uuid4())

    assert await store.count_runs(ada.id, "p", NOW) == 2
    assert await store.count_runs(ada.id, "p", NOW + timedelta(seconds=30)) == 1
    assert await store.count_runs(ada.id, "q", NOW) == 0

    changed = await change_plan(engine, " ADA@example.org ", Plan.PRO)
    assert changed == ada.model_copy(update={"plan": Plan.PRO})
    until = NOW + timedelta(days=1)
    await store.open_session(ada, "a3", opened_at=NOW, expires_at=until)  # Cognito knows no plans
    assert await store.session_account("a3", NOW) == changed
    assert await change_plan(engine, bob.email) == bob
    assert await change_plan(engine, "nobody@example.org", Plan.PRO) is None

    await store.close_sessions_of(ada.email)
    assert await store.session_account("a2", NOW) is None
    assert await store.session_account("b", NOW) == bob

    await store.delete(ada.id)
    async with engine.begin() as db:
        assert (await db.execute(select(runs.c.id))).scalars().all() == [others]
        assert (await db.execute(select(func.count()).select_from(accounts))).scalar_one() == 1
        assert (await db.execute(select(func.count()).select_from(sessions))).scalar_one() == 1


async def test_devices_are_listed_and_signed_out(engine: AsyncEngine) -> None:
    store = PostgresAccountStore(engine)
    ada, bob = (Account(id=uuid4(), email=f"{n}@example.org") for n in ("ada", "bob"))
    for person, token, days in ((ada, "a1", 9), (ada, "a2", 9), (ada, "old", 0), (bob, "b", 9)):
        until = NOW + timedelta(days=days)
        await store.open_session(person, token, opened_at=NOW, expires_at=until, device=token)

    async def named(person: Account, token: str, now: datetime) -> list[tuple[str, bool]]:
        return [(d.name, d.current) for d in await store.devices(person.id, token, now)]

    soon, later = NOW + timedelta(minutes=5), NOW + timedelta(hours=2)
    assert await store.session_account("a1", soon) == ada
    assert {d.last_seen_at for d in await store.devices(ada.id, "a1", soon)} == {NOW}
    assert await store.session_account("a2", later) == ada
    assert await named(ada, "a1", later) == [("a2", False), ("a1", True)]  # last used first
    assert (await store.devices(ada.id, "a1", later))[0].last_seen_at == later

    (bobs,) = await store.devices(bob.id, "b", later)
    assert not await store.close_device(ada.id, bobs.id)  # someone else's
    second = (await store.devices(ada.id, "a1", later))[0]
    assert await store.close_device(ada.id, second.id)
    assert not await store.close_device(ada.id, second.id)
    assert await store.session_account("a2", later) is None

    await store.open_session(ada, "a3", opened_at=later, expires_at=NOW + timedelta(days=9))
    await store.close_other_sessions(ada.id, "a3")
    assert await named(ada, "a3", later) == [("", True)]
    assert await named(bob, "b", later) == [("b", True)]
