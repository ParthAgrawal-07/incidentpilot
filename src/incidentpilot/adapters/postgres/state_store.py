"""StateStore on Postgres: each run save and step result is a checkpoint to resume from."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from incidentpilot.adapters.postgres.tables import runs, step_results
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.state_store import StaleClaimError
from incidentpilot.domain.run import Run, RunStatus, StepResult


class PostgresStateStore:
    """Runs are stored whole as JSONB (one row each); step results once per idempotency key."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._owner: ContextVar[Claim | None] = ContextVar("owner", default=None)
        self._cached: ContextVar[set[str] | None] = ContextVar("cached", default=None)

    async def dispatch(self, queue: RunQueue, run_id: UUID | None = None) -> None:
        """Publish committed pending runs. A crash after publish may redeliver the ID."""
        query = select(runs.c.id).where(runs.c.dispatch_pending).order_by(runs.c.created_at)
        if run_id is not None:
            query = query.where(runs.c.id == run_id)
        async with self._engine.begin() as conn:
            ids = await conn.scalars(query.limit(50).with_for_update(skip_locked=True))
            for rid in ids:
                await queue.enqueue(rid)
                await conn.execute(
                    update(runs).where(runs.c.id == rid).values(dispatch_pending=False)
                )

    @asynccontextmanager
    async def claim_scope(self, claim: Claim, queue: RunQueue, ttl: float) -> AsyncIterator[None]:
        # Lock before revalidating the Redis lease so a paused owner cannot
        # replace a newer fence. Child tasks inherit the token and cache.
        async with self._engine.begin() as conn:
            row = select(runs.c.id).where(runs.c.id == claim.run_id).with_for_update()
            if await conn.scalar(row) is not None:
                if not await queue.renew(claim, ttl):
                    raise StaleClaimError
                await conn.execute(
                    update(runs)
                    .where(runs.c.id == claim.run_id)
                    .values(owner=claim.token, dispatch_pending=False)
                )
        owner = self._owner.set(claim)
        cached = self._cached.set(set())
        try:
            yield
        finally:
            self._owner.reset(owner)
            self._cached.reset(cached)

    async def _check_owner(self, conn: AsyncConnection) -> None:
        claim = self._owner.get()
        if claim is not None:
            current = await conn.scalar(
                select(runs.c.owner).where(runs.c.id == claim.run_id).with_for_update()
            )
            if current != claim.token:
                raise StaleClaimError

    def _document(self, run: Run) -> dict[str, Any]:
        # During execution immutable outputs already live in step_results.
        # Terminal/approval snapshots stay self-contained for history and reviews.
        cached = self._cached.get()
        if run.status is not RunStatus.RUNNING or not cached:
            return run.model_dump(mode="json")
        refs = {
            sid: {"output", "findings", "evidence"}
            for sid, state in run.steps.items()
            if state.status.value == "succeeded" and run.idempotency_key(sid) in cached
        }
        doc = run.model_dump(mode="json", exclude={"steps": refs})
        doc["result_refs"] = list(refs)
        return doc

    async def save_run(self, run: Run) -> None:
        await self._save(run, dispatch=False)

    async def save_for_dispatch(self, run: Run) -> None:
        await self._save(run, dispatch=True)

    async def _save(self, run: Run, *, dispatch: bool) -> None:
        document = self._document(run)
        statement = insert(runs).values(
            dispatch_pending=dispatch,
            id=run.id,
            incident_id=run.incident_id,
            status=run.status.value,
            document=document,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[runs.c.id],
            set_={"status": run.status.value, "document": document, "updated_at": func.now()},
        )
        async with self._engine.begin() as connection:
            await self._check_owner(connection)
            await connection.execute(statement)

    async def load_run(self, run_id: UUID) -> Run | None:
        async with self._engine.connect() as connection:
            document = await connection.scalar(select(runs.c.document).where(runs.c.id == run_id))
            if document is None:
                return None
            refs = document.pop("result_refs", [])
            if refs:
                keys = {f"{run_id}:{sid}": sid for sid in refs}
                rows = await connection.execute(
                    select(step_results.c.key, step_results.c.result).where(
                        step_results.c.key.in_(keys)
                    )
                )
                for key, payload in rows:
                    sid = keys.pop(key)
                    document["steps"][sid].update(
                        {k: payload[k] for k in ("output", "findings", "evidence")}
                    )
                    self._remember(key)
                if keys:
                    msg = "checkpoint references missing results"
                    raise RuntimeError(msg)
        return Run.model_validate(document)

    def _remember(self, key: str) -> None:
        cached = self._cached.get()
        if cached is not None:
            cached.add(key)

    async def runs_with_status(self, *statuses: RunStatus) -> list[Run]:
        """Every run in one of these statuses, oldest first (for indexing, not for workers)."""
        query = (
            select(runs.c.document)
            .where(runs.c.status.in_([s.value for s in statuses]))
            .order_by(runs.c.created_at)
        )
        async with self._engine.connect() as connection:
            documents = (await connection.scalars(query)).all()
        result = []
        for doc in documents:
            if "result_refs" in doc:
                loaded = await self.load_run(UUID(doc["id"]))
                if loaded and loaded.status in statuses:
                    result.append(loaded)
            else:
                result.append(Run.model_validate(doc))
        return result

    async def get_step_result(self, key: str) -> StepResult | None:
        async with self._engine.connect() as connection:
            result = await connection.scalar(
                select(step_results.c.result).where(step_results.c.key == key)
            )
        if result is None:
            return None
        self._remember(key)
        return StepResult.model_validate(result)

    async def put_step_result(self, key: str, result: StepResult) -> None:
        statement = (
            insert(step_results)
            .values(key=key, result=result.model_dump(mode="json"))
            .on_conflict_do_nothing(index_elements=[step_results.c.key])
        )
        async with self._engine.begin() as connection:
            await self._check_owner(connection)
            await connection.execute(statement)
        self._remember(key)
