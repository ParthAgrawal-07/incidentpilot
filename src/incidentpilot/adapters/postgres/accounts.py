"""AccountStore on Postgres: accounts, hashed sessions and run history (ADR-0038).

Every transaction gives up the database user's rights for those of ``incidentpilot_person`` and says
who is asking. Row level security then shows that person's rows only (ADR-0059), so a query that
forgets its ``where`` finds nothing of anyone else's.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from incidentpilot.adapters.postgres.tables import account_runs, accounts, runs, sessions
from incidentpilot.domain.accounts import Account, Device, StartedRun
from incidentpilot.domain.paging import Mark
from incidentpilot.domain.plans import Plan

PERSON_ROLE = "incidentpilot_person"
SEEN_EVERY = timedelta(hours=1)
"""How stale "last used" may get, so that not every request writes to the database."""


async def _name(
    db: AsyncConnection, *, account: str = "", session: str = "", email: str = ""
) -> None:
    """Say who is asking, until the transaction ends. All three each time, so none is left over."""
    await db.execute(
        select(
            func.set_config("role", PERSON_ROLE, True),
            func.set_config("incidentpilot.account", account, True),
            func.set_config("incidentpilot.session", session, True),
            func.set_config("incidentpilot.email", email, True),
        )
    )


class PostgresAccountStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def transaction(
        self, *, account: UUID | None = None, session: str = "", email: str = ""
    ) -> AsyncIterator[AsyncConnection]:
        """A transaction that can only see the rows of the person named."""
        async with self._engine.begin() as db:
            named = "" if account is None else str(account)
            await _name(db, account=named, session=session, email=email)
            yield db

    async def open_session(
        self,
        account: Account,
        token_hash: str,
        *,
        opened_at: datetime,
        expires_at: datetime,
        device: str = "",
    ) -> None:
        told = {"email": account.email, "two_factor": account.two_factor}
        person = insert(accounts).values(id=account.id, **told)
        async with self.transaction(account=account.id) as db:
            await db.execute(
                person.on_conflict_do_update(index_elements=[accounts.c.id], set_=told)
            )
            await db.execute(
                insert(sessions).values(
                    token_hash=token_hash,
                    account_id=account.id,
                    expires_at=expires_at,
                    device=device,
                    opened_at=opened_at,
                    last_seen_at=opened_at,
                )
            )

    async def session_account(self, token_hash: str, now: datetime) -> Account | None:
        person = (accounts.c.id, accounts.c.email, accounts.c.two_factor, accounts.c.plan)
        query = (
            select(*person, sessions.c.last_seen_at)
            .join(sessions, sessions.c.account_id == accounts.c.id)
            .where(sessions.c.token_hash == token_hash, sessions.c.expires_at > now)
        )
        async with self.transaction(session=token_hash) as db:
            row = (await db.execute(query)).one_or_none()
            if row is None:
                return None
            if now - row.last_seen_at >= SEEN_EVERY:
                this = sessions.c.token_hash == token_hash
                await db.execute(update(sessions).where(this).values(last_seen_at=now))
        return Account(id=row.id, email=row.email, two_factor=row.two_factor, plan=row.plan)

    async def devices(self, account_id: UUID, token_hash: str, now: datetime) -> list[Device]:
        query = (
            select(sessions)
            .where(sessions.c.account_id == account_id, sessions.c.expires_at > now)
            .order_by(sessions.c.last_seen_at.desc(), sessions.c.id)
        )
        async with self.transaction(account=account_id) as db:
            rows = (await db.execute(query)).all()
        return [
            Device(
                id=row.id,
                name=row.device,
                opened_at=row.opened_at,
                last_seen_at=row.last_seen_at,
                current=row.token_hash == token_hash,
            )
            for row in rows
        ]

    async def close_device(self, account_id: UUID, device_id: UUID) -> bool:
        query = (
            delete(sessions)
            .where(sessions.c.account_id == account_id, sessions.c.id == device_id)
            .returning(sessions.c.id)
        )
        async with self.transaction(account=account_id) as db:
            return (await db.execute(query)).one_or_none() is not None

    async def close_other_sessions(self, account_id: UUID, token_hash: str) -> None:
        others = (sessions.c.account_id == account_id, sessions.c.token_hash != token_hash)
        async with self.transaction(account=account_id) as db:
            await db.execute(delete(sessions).where(*others))

    async def set_two_factor(self, account_id: UUID, on: bool) -> None:
        async with self.transaction(account=account_id) as db:
            await db.execute(
                update(accounts).where(accounts.c.id == account_id).values(two_factor=on)
            )

    async def close_session(self, token_hash: str) -> None:
        async with self.transaction(session=token_hash) as db:
            await db.execute(delete(sessions).where(sessions.c.token_hash == token_hash))

    async def close_sessions_of(self, email: str) -> None:
        people = select(accounts.c.id).where(accounts.c.email == email)
        async with self.transaction(email=email) as db:
            for person in (await db.execute(people)).scalars().all():
                await _name(db, account=str(person))
                await db.execute(delete(sessions).where(sessions.c.account_id == person))

    async def add_run(self, account_id: UUID, run: StartedRun) -> None:
        async with self.transaction(account=account_id) as db:
            await db.execute(
                insert(account_runs)
                .values(account_id=account_id, **run.model_dump())
                .on_conflict_do_nothing()
            )

    async def runs(
        self, account_id: UUID, limit: int, before: Mark | None = None, preset: str | None = None
    ) -> list[StartedRun]:
        query = (
            select(account_runs.c.run_id, account_runs.c.preset, account_runs.c.started_at)
            .where(account_runs.c.account_id == account_id, account_runs.c.hidden_at.is_(None))
            .order_by(account_runs.c.started_at.desc(), account_runs.c.run_id.desc())
            .limit(limit)
        )
        if preset is not None:
            query = query.where(account_runs.c.preset == preset)
        if before is not None:
            query = query.where(tuple_(account_runs.c.started_at, account_runs.c.run_id) < before)
        async with self.transaction(account=account_id) as db:
            rows = (await db.execute(query)).all()
        return [
            StartedRun(run_id=row.run_id, preset=row.preset, started_at=row.started_at)
            for row in rows
        ]

    async def has_run(self, account_id: UUID, run_id: UUID) -> bool:
        query = select(account_runs.c.run_id).where(
            account_runs.c.account_id == account_id, account_runs.c.run_id == run_id
        )
        async with self.transaction(account=account_id) as db:
            return (await db.execute(query)).one_or_none() is not None

    async def count_runs(self, account_id: UUID, preset: str, since: datetime) -> int:
        query = (
            select(func.count())
            .select_from(account_runs)
            .where(
                account_runs.c.account_id == account_id,
                account_runs.c.preset == preset,
                account_runs.c.started_at >= since,
            )
        )
        async with self.transaction(account=account_id) as db:
            return (await db.execute(query)).scalar_one()

    async def hide_runs(
        self, account_id: UUID, run_ids: Collection[UUID], at: datetime | None
    ) -> bool:
        query = (
            update(account_runs)
            .where(account_runs.c.account_id == account_id, account_runs.c.run_id.in_(run_ids))
            .values(hidden_at=at)
            .returning(account_runs.c.run_id)
        )
        async with self.transaction(account=account_id) as db:
            return bool((await db.execute(query)).all())

    async def delete(self, account_id: UUID) -> None:
        own = select(account_runs.c.run_id).where(account_runs.c.account_id == account_id)
        async with self.transaction(account=account_id) as db:
            await db.execute(delete(runs).where(runs.c.id.in_(own)))
            await db.execute(delete(accounts).where(accounts.c.id == account_id))


async def change_plan(engine: AsyncEngine, email: str, plan: Plan | None = None) -> Account | None:
    """The account with this address, after an optional change of its plan. For the command line: it
    uses the database user's own rights, which no request of a person has (ADR-0073)."""
    this = accounts.c.email == email.strip().lower()
    async with engine.begin() as db:
        if plan is not None:
            await db.execute(update(accounts).where(this).values(plan=plan.value))
        columns = (accounts.c.id, accounts.c.email, accounts.c.two_factor, accounts.c.plan)
        # An address that was deleted and signed up again can have only one account in Cognito.
        query = select(*columns).where(this).order_by(accounts.c.created_at.desc()).limit(1)
        row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    return Account(id=row.id, email=row.email, two_factor=row.two_factor, plan=row.plan)
