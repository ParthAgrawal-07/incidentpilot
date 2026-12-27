"""AccountStore on Postgres: accounts, hashed sessions and run history (ADR-0038)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.tables import account_runs, accounts, runs, sessions
from incidentpilot.domain.accounts import Account, StartedRun
from incidentpilot.domain.paging import Mark


class PostgresAccountStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def open_session(self, account: Account, token_hash: str, expires_at: datetime) -> None:
        person = insert(accounts).values(id=account.id, email=account.email)
        async with self._engine.begin() as db:
            await db.execute(
                person.on_conflict_do_update(
                    index_elements=[accounts.c.id], set_={"email": account.email}
                )
            )
            await db.execute(
                insert(sessions).values(
                    token_hash=token_hash, account_id=account.id, expires_at=expires_at
                )
            )

    async def session_account(self, token_hash: str, now: datetime) -> Account | None:
        query = (
            select(accounts.c.id, accounts.c.email)
            .join(sessions, sessions.c.account_id == accounts.c.id)
            .where(sessions.c.token_hash == token_hash, sessions.c.expires_at > now)
        )
        async with self._engine.begin() as db:
            row = (await db.execute(query)).one_or_none()
        return None if row is None else Account(id=row.id, email=row.email)

    async def close_session(self, token_hash: str) -> None:
        async with self._engine.begin() as db:
            await db.execute(delete(sessions).where(sessions.c.token_hash == token_hash))

    async def close_sessions_of(self, email: str) -> None:
        people = select(accounts.c.id).where(accounts.c.email == email)
        async with self._engine.begin() as db:
            await db.execute(delete(sessions).where(sessions.c.account_id.in_(people)))

    async def add_run(self, account_id: UUID, run: StartedRun) -> None:
        async with self._engine.begin() as db:
            await db.execute(
                insert(account_runs)
                .values(account_id=account_id, **run.model_dump())
                .on_conflict_do_nothing()
            )

    async def runs(
        self, account_id: UUID, limit: int, before: Mark | None = None
    ) -> list[StartedRun]:
        query = (
            select(account_runs.c.run_id, account_runs.c.preset, account_runs.c.started_at)
            .where(account_runs.c.account_id == account_id, account_runs.c.hidden_at.is_(None))
            .order_by(account_runs.c.started_at.desc(), account_runs.c.run_id.desc())
            .limit(limit)
        )
        if before is not None:
            query = query.where(tuple_(account_runs.c.started_at, account_runs.c.run_id) < before)
        async with self._engine.begin() as db:
            rows = (await db.execute(query)).all()
        return [
            StartedRun(run_id=row.run_id, preset=row.preset, started_at=row.started_at)
            for row in rows
        ]

    async def hide_run(self, account_id: UUID, run_id: UUID, at: datetime | None) -> bool:
        query = (
            update(account_runs)
            .where(account_runs.c.account_id == account_id, account_runs.c.run_id == run_id)
            .values(hidden_at=at)
            .returning(account_runs.c.run_id)
        )
        async with self._engine.begin() as db:
            return (await db.execute(query)).one_or_none() is not None

    async def delete(self, account_id: UUID) -> None:
        own = select(account_runs.c.run_id).where(account_runs.c.account_id == account_id)
        async with self._engine.begin() as db:
            await db.execute(delete(runs).where(runs.c.id.in_(own)))
            await db.execute(delete(accounts).where(accounts.c.id == account_id))
