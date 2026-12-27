"""Accounts on real Postgres (ADR-0038)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.accounts import PostgresAccountStore
from incidentpilot.adapters.postgres.tables import accounts, runs, sessions
from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.paging import Mark

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


async def test_sessions_history_and_deletion(engine: AsyncEngine) -> None:
    store = PostgresAccountStore(engine)
    ada, bob = (Account(id=uuid4(), email=f"{n}@example.org") for n in ("ada", "bob"))
    for person, token in ((ada, "a1"), (ada, "a2"), (bob, "b")):
        await store.open_session(person, token, NOW + timedelta(days=1))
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

    assert await store.hide_run(ada.id, second, NOW)
    assert not await store.hide_run(ada.id, others, NOW)  # someone else's
    assert [run.run_id for run in await store.runs(ada.id, 10)] == [first]
    assert [run.run_id for run in await store.runs(bob.id, 10)] == [others]
    assert await store.hide_run(ada.id, second, None)
    assert [run.run_id for run in await store.runs(ada.id, 10)] == [second, first]
    assert await store.hide_run(ada.id, second, NOW)  # hidden runs go with the account too

    await store.close_sessions_of(ada.email)
    assert await store.session_account("a2", NOW) is None
    assert await store.session_account("b", NOW) == bob

    await store.delete(ada.id)
    async with engine.begin() as db:
        assert (await db.execute(select(runs.c.id))).scalars().all() == [others]
        assert (await db.execute(select(func.count()).select_from(accounts))).scalar_one() == 1
        assert (await db.execute(select(func.count()).select_from(sessions))).scalar_one() == 1
