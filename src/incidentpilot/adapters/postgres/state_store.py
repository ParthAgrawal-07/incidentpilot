"""StateStore on Postgres: each run save and step result is a checkpoint to resume from.

A run is stored as rows (IP-36, ADR-0030): its header in ``runs``, one row per step in
``run_steps``, and each step's findings and evidence in ``run_findings`` and ``run_evidence``.
A save writes only the header and steps whose content changed since this store last wrote or
read the run, so a long run does not rewrite every earlier step's evidence on each checkpoint.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from sqlalchemy import Row, Table, delete, func, select, update
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from incidentpilot.adapters.postgres.run_rows import RunRows, StepRows, from_rows, to_rows
from incidentpilot.adapters.postgres.tables import (
    run_evidence,
    run_findings,
    run_steps,
    runs,
    step_results,
)
from incidentpilot.domain.memory import is_urgent
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.state_store import StaleClaimError
from incidentpilot.domain.run import Run, RunStatus, StepResult

HEADER = "\x00header"
"""Key of the header's digest among a run's step digests (no step id starts with NUL)."""
BATCH = 50
"""Runs read together by ``load_runs``: whole runs, evidence included, are held in memory."""
MAX_REMEMBERED_RUNS = 1024
"""Runs whose written digests are kept; older ones are written in full on their next save."""


class PostgresStateStore:
    """Runs as rows, written incrementally; step results once per idempotency key."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._owner: ContextVar[Claim | None] = ContextVar("owner", default=None)
        self._written: OrderedDict[UUID, dict[str, str]] = OrderedDict()
        """Per run, the digest of each row as this store last wrote or read it."""

    async def dispatch(self, queue: RunQueue, run_id: UUID | None = None) -> None:
        """Publish committed pending runs. A crash after publish may redeliver the ID."""
        query = (
            select(runs.c.id, runs.c.urgent)
            .where(runs.c.dispatch_pending)
            .order_by(runs.c.created_at)
        )
        if run_id is not None:
            query = query.where(runs.c.id == run_id)
        async with self._engine.begin() as conn:
            found = await conn.execute(query.limit(50).with_for_update(skip_locked=True))
            for rid, urgent in found:
                await queue.enqueue(rid, urgent=urgent)
                await conn.execute(
                    update(runs).where(runs.c.id == rid).values(dispatch_pending=False)
                )

    @asynccontextmanager
    async def claim_scope(self, claim: Claim, queue: RunQueue, ttl: float) -> AsyncIterator[None]:
        # Lock before revalidating the Redis lease so a paused owner cannot
        # replace a newer fence. Child tasks inherit the token.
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
        try:
            yield
        finally:
            self._owner.reset(owner)

    async def _check_owner(self, conn: AsyncConnection) -> None:
        claim = self._owner.get()
        if claim is not None:
            current = await conn.scalar(
                select(runs.c.owner).where(runs.c.id == claim.run_id).with_for_update()
            )
            if current != claim.token:
                raise StaleClaimError

    async def save_run(self, run: Run) -> None:
        await self._save(run, dispatch=False)

    async def save_for_dispatch(self, run: Run) -> None:
        await self._save(run, dispatch=True)

    async def _save(self, run: Run, *, dispatch: bool) -> None:
        rows = to_rows(run)
        seen = self._written.get(run.id, {})
        changed = [s for s in rows.steps if seen.get(s.step_id) != s.digest]
        async with self._engine.begin() as connection:
            await self._check_owner(connection)
            if dispatch or seen.get(HEADER) != rows.header_digest:
                await connection.execute(_upsert_header(run, rows.header, dispatch))
            for step in changed:
                await _write_step(connection, run.id, step)
        self._remember(run.id, rows)

    def _remember(self, run_id: UUID, rows: RunRows) -> None:
        """What the database now holds for this run, as digests; the oldest runs are dropped."""
        digests = {s.step_id: s.digest for s in rows.steps}
        self._written[run_id] = {HEADER: rows.header_digest, **digests}
        self._written.move_to_end(run_id)
        while len(self._written) > MAX_REMEMBERED_RUNS:
            self._written.popitem(last=False)

    async def load_run(self, run_id: UUID) -> Run | None:
        async with self._engine.connect() as connection:
            run = (await _load(connection, [run_id])).get(run_id)
        if run is not None:
            self._remember(run.id, to_rows(run))
        return run

    async def load_runs(self, run_ids: Sequence[UUID]) -> list[Run]:
        """Four queries for every ``BATCH`` runs, however many steps they have (ADR-0054)."""
        found: dict[UUID, Run] = {}
        async with self._engine.connect() as connection:
            for start in range(0, len(run_ids), BATCH):
                found |= await _load(connection, run_ids[start : start + BATCH])
        for run_id in found:
            # Working out what each row held is only worth it for a run about to be saved.
            # Without it, a save after this writes the whole run, which is always right.
            self._written.pop(run_id, None)
        return [found[run_id] for run_id in run_ids if run_id in found]

    async def runs_with_status(self, *statuses: RunStatus) -> list[Run]:
        """Every run in one of these statuses, oldest first (for indexing, not for workers)."""
        query = (
            select(runs.c.id)
            .where(runs.c.status.in_([s.value for s in statuses]))
            .order_by(runs.c.created_at)
        )
        async with self._engine.connect() as connection:
            ids = (await connection.scalars(query)).all()
        return [run for run in await self.load_runs(ids) if run.status in statuses]

    async def newest(self, status: RunStatus, limit: int) -> list[Run]:
        """The latest runs that ended in ``status``, newest first."""
        query = (
            select(runs.c.id)
            .where(runs.c.status == status.value)
            .order_by(runs.c.updated_at.desc())
            .limit(limit)
        )
        async with self._engine.connect() as connection:
            ids = (await connection.scalars(query)).all()
        return await self.load_runs(ids)

    async def get_step_result(self, key: str) -> StepResult | None:
        async with self._engine.connect() as connection:
            result = await connection.scalar(
                select(step_results.c.result).where(step_results.c.key == key)
            )
        return None if result is None else StepResult.model_validate(result)

    async def put_step_result(self, key: str, result: StepResult) -> None:
        statement = (
            insert(step_results)
            .values(key=key, result=result.model_dump(mode="json"))
            .on_conflict_do_nothing(index_elements=[step_results.c.key])
        )
        async with self._engine.begin() as connection:
            await self._check_owner(connection)
            await connection.execute(statement)


def _upsert_header(run: Run, header: dict[str, Any], dispatch: bool) -> Insert:
    statement = insert(runs).values(
        dispatch_pending=dispatch,
        id=run.id,
        incident_id=run.incident_id,
        status=run.status.value,
        document=header,
        urgent=is_urgent(run),
    )
    return statement.on_conflict_do_update(
        index_elements=[runs.c.id],
        set_={"status": run.status.value, "document": header, "updated_at": func.now()},
    )


async def _write_step(connection: AsyncConnection, run_id: UUID, step: StepRows) -> None:
    """Replace one step's row and its findings and evidence."""
    upsert = insert(run_steps).values(
        run_id=run_id,
        step_id=step.step_id,
        position=step.position,
        definition=step.definition,
        state=step.state,
    )
    await connection.execute(
        upsert.on_conflict_do_update(
            index_elements=[run_steps.c.run_id, run_steps.c.step_id],
            set_={k: upsert.excluded[k] for k in ("position", "definition", "state")},
        )
    )
    for table, items in ((run_findings, step.findings), (run_evidence, step.evidence)):
        await connection.execute(
            delete(table).where(table.c.run_id == run_id, table.c.step_id == step.step_id)
        )
        if items:
            await connection.execute(
                insert(table),
                [
                    {"run_id": run_id, "step_id": step.step_id, "position": n, "item": item}
                    for n, item in enumerate(items)
                ],
            )


async def _load(connection: AsyncConnection, run_ids: Sequence[UUID]) -> dict[UUID, Run]:
    headers = (
        await connection.execute(select(runs.c.id, runs.c.document).where(runs.c.id.in_(run_ids)))
    ).all()
    if not headers:
        return {}
    steps: dict[UUID, list[Row[Any]]] = {}
    for row in await connection.execute(select(run_steps).where(run_steps.c.run_id.in_(run_ids))):
        steps.setdefault(row.run_id, []).append(row)
    findings = await _items(connection, run_findings, run_ids)
    evidence = await _items(connection, run_evidence, run_ids)
    return {
        run_id: from_rows(
            document,
            (
                StepRows(
                    step_id=row.step_id,
                    position=row.position,
                    definition=row.definition,
                    state=row.state,
                    findings=tuple(findings.get((run_id, row.step_id), ())),
                    evidence=tuple(evidence.get((run_id, row.step_id), ())),
                )
                for row in steps.get(run_id, ())
            ),
        )
        for run_id, document in headers
    }


async def _items(
    connection: AsyncConnection, table: Table, run_ids: Sequence[UUID]
) -> dict[tuple[UUID, str], list[dict[str, Any]]]:
    """The runs' findings or evidence, grouped by run and step, each in order."""
    rows = await connection.execute(
        select(table.c.run_id, table.c.step_id, table.c.item)
        .where(table.c.run_id.in_(run_ids))
        .order_by(table.c.run_id, table.c.step_id, table.c.position)
    )
    grouped: dict[tuple[UUID, str], list[dict[str, Any]]] = {}
    for run_id, step_id, item in rows:
        grouped.setdefault((run_id, step_id), []).append(item)
    return grouped
