"""Row level security on real Postgres (ADR-0059): the database itself keeps people apart."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres import create_engine
from incidentpilot.adapters.postgres.accounts import PERSON_ROLE, PostgresAccountStore
from incidentpilot.adapters.postgres.tables import (
    account_runs,
    accounts,
    audit_events,
    runs,
    sessions,
)
from incidentpilot.domain.accounts import Account, StartedRun
from tests.integration.conftest import Services

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
TABLES = (accounts, sessions, account_runs, runs)


async def two_people(engine: AsyncEngine) -> tuple[PostgresAccountStore, Account, Account, UUID]:
    """Ada and Bob, each with a session and a run. The last id is Bob's run."""
    store = PostgresAccountStore(engine)
    people = [Account(id=uuid4(), email=f"{name}@example.org") for name in ("ada", "bob")]
    run_id = uuid4()
    for person in people:
        run_id = uuid4()
        async with engine.begin() as db:
            await db.execute(insert(runs).values(id=run_id, status="succeeded", document={}))
        until = NOW + timedelta(days=1)
        await store.open_session(person, person.email, opened_at=NOW, expires_at=until)
        await store.add_run(person.id, StartedRun(run_id=run_id, preset="p", started_at=NOW))
    return store, people[0], people[1], run_id


async def test_a_query_without_a_where_finds_only_the_persons_own_rows(engine: AsyncEngine) -> None:
    store, ada, _, _ = await two_people(engine)
    async with store.transaction(account=ada.id) as db:
        assert (await db.execute(select(accounts.c.email))).scalars().all() == [ada.email]
        for table in TABLES:
            column = next(iter(table.primary_key.columns))
            assert len((await db.execute(select(column))).all()) == 1, table.name


async def test_nobody_named_sees_nothing(engine: AsyncEngine) -> None:
    store, *_ = await two_people(engine)
    async with store.transaction() as db:
        for table in TABLES:
            column = next(iter(table.primary_key.columns))
            assert (await db.execute(select(column))).all() == [], table.name


async def test_nobody_can_change_or_write_someone_elses_rows(engine: AsyncEngine) -> None:
    store, ada, bob, bobs_run = await two_people(engine)
    async with store.transaction(account=ada.id) as db:
        gone = await db.execute(delete(runs).where(runs.c.id == bobs_run))
        moved = await db.execute(update(account_runs).values(account_id=ada.id))
        assert (gone.rowcount, moved.rowcount) == (0, 1)  # one: her own, unchanged
    row = {"run_id": uuid4(), "account_id": bob.id, "preset": "p", "started_at": NOW}
    with pytest.raises(DBAPIError, match="row-level security"):
        async with store.transaction(account=ada.id) as db:
            await db.execute(insert(account_runs).values(**row))


async def test_the_role_can_reach_nothing_but_the_account_tables(engine: AsyncEngine) -> None:
    store, ada, _, _ = await two_people(engine)
    for query in (
        select(audit_events.c.id),
        select(runs.c.document),
        text("select 1 from documents"),
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with store.transaction(account=ada.id) as db:
                await db.execute(query)


async def test_the_connection_forgets_who_asked(services: Services, engine: AsyncEngine) -> None:
    """The pool hands the same connection to the next request."""
    _, ada, _, _ = await two_people(engine)
    single = create_engine(services.database_url, pool_size=1)
    try:
        await PostgresAccountStore(single).runs(ada.id, 10)
        with pytest.raises(RuntimeError):
            async with PostgresAccountStore(single).transaction(account=ada.id):
                raise RuntimeError
        async with single.begin() as db:
            named = func.current_setting("incidentpilot.account", True)
            user, account = (await db.execute(select(func.current_user(), named))).one()
            assert user != PERSON_ROLE
            assert not account
            everyone = select(func.count()).select_from(accounts)
            assert (await db.execute(everyone)).scalar_one() == 2  # the API's own rights are back
    finally:
        await single.dispose()


async def test_it_also_works_for_a_database_user_who_is_no_superuser(engine: AsyncEngine) -> None:
    """Managed databases do not give superusers: such a user may create roles, and that is all."""
    name = f"owner_{uuid4().hex[:8]}"
    async with engine.begin() as db:
        await db.execute(text(f"create role {name} login createrole password 'test'"))
        await db.execute(text(f"grant {PERSON_ROLE} to {name}"))
    _, ada, _, _ = await two_people(engine)
    async with engine.connect() as db:
        await db.execute(text(f"set role {name}"))
        await db.execute(select(func.set_config("role", PERSON_ROLE, True)))
        await db.execute(select(func.set_config("incidentpilot.account", str(ada.id), True)))
        assert (await db.execute(select(accounts.c.email))).scalars().all() == [ada.email]
        await db.rollback()
        await db.execute(text("reset role"))
    async with engine.begin() as db:
        await db.execute(text(f"drop owned by {name}"))
        await db.execute(text(f"drop role {name}"))


async def test_no_request_of_a_person_can_change_a_plan(engine: AsyncEngine) -> None:
    """ADR-0073: the role may change what is the person's own, and the plan is not."""
    store, ada, _, _ = await two_people(engine)
    async with store.transaction(account=ada.id) as db:
        await db.execute(update(accounts).values(two_factor=True))
    for query in (
        update(accounts).values(plan="team"),
        insert(accounts).values(id=uuid4(), email=ada.email, plan="team"),
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with store.transaction(account=ada.id) as db:
                await db.execute(query)
