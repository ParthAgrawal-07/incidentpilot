"""StateStore on Postgres: each run save and step result is a checkpoint to resume from."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.tables import runs, step_results
from incidentpilot.domain.run import Run, RunStatus, StepResult


class PostgresStateStore:
    """Runs are stored whole as JSONB (one row each); step results once per idempotency key."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def save_run(self, run: Run) -> None:
        document = run.model_dump(mode="json")
        statement = insert(runs).values(
            id=run.id, incident_id=run.incident_id, status=run.status.value, document=document
        )
        statement = statement.on_conflict_do_update(
            index_elements=[runs.c.id],
            set_={"status": run.status.value, "document": document, "updated_at": func.now()},
        )
        async with self._engine.begin() as connection:
            await connection.execute(statement)

    async def load_run(self, run_id: UUID) -> Run | None:
        async with self._engine.connect() as connection:
            document = await connection.scalar(select(runs.c.document).where(runs.c.id == run_id))
        return None if document is None else Run.model_validate(document)

    async def runs_with_status(self, *statuses: RunStatus) -> list[Run]:
        """Every run in one of these statuses, oldest first (for indexing, not for workers)."""
        query = (
            select(runs.c.document)
            .where(runs.c.status.in_([s.value for s in statuses]))
            .order_by(runs.c.created_at)
        )
        async with self._engine.connect() as connection:
            documents = (await connection.scalars(query)).all()
        return [Run.model_validate(document) for document in documents]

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
            await connection.execute(statement)
