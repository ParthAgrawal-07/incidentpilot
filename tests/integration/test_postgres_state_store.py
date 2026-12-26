"""PostgresStateStore against a real Postgres: the shared contract, migrations and JSON shape."""

import asyncio
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.memory import InMemoryRunQueue
from incidentpilot.adapters.postgres import PostgresStateStore, async_url, create_engine, migrate
from incidentpilot.adapters.postgres.engine import downgrade
from incidentpilot.adapters.postgres.tables import runs, step_results
from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.ports.state_store import StaleClaimError
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepState, StepStatus
from tests.integration.conftest import Services, table_names
from tests.support.contracts import StateStoreContract
from tests.support.orchestration import new_run, step

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class TestPostgresStateStore(StateStoreContract):
    @pytest.fixture
    def store(self, engine: AsyncEngine) -> PostgresStateStore:
        return PostgresStateStore(engine)


async def test_migrations_go_up_and_down_cleanly(engine: AsyncEngine) -> None:
    assert {"runs", "step_results", "documents", "alembic_version"} <= await table_names(engine)
    await downgrade(engine)
    assert await table_names(engine) == {"alembic_version"}
    await migrate(engine)
    await migrate(engine)  # upgrading twice is a no-op
    assert {"runs", "step_results"} <= await table_names(engine)


async def test_status_column_follows_the_run(engine: AsyncEngine) -> None:
    store = PostgresStateStore(engine)
    run = new_run(step("a"))
    await store.save_run(run)
    await store.save_run(run.move_to(RunStatus.RUNNING))
    async with engine.connect() as connection:
        row = (await connection.execute(select(runs).where(runs.c.id == run.id))).one()
    assert row.status == "running"
    assert row.incident_id == run.incident_id
    assert row.document["status"] == "running"
    assert row.updated_at >= row.created_at


async def test_a_run_saved_by_one_connection_pool_loads_in_another(engine: AsyncEngine) -> None:
    run = new_run(step("a"), step("b", "a"))
    await PostgresStateStore(engine).save_run(run)
    other = create_engine(str(engine.url.render_as_string(hide_password=False)))
    try:
        assert await PostgresStateStore(other).load_run(run.id) == run
        assert await PostgresStateStore(other).load_run(uuid4()) is None
    finally:
        await other.dispose()


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgresql://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
        ("postgres://u:p@h/d", "postgresql+asyncpg://u:p@h/d"),
        ("postgresql+psycopg2://u@h/d", "postgresql+asyncpg://u@h/d"),
        ("postgresql+psycopg://u@h/d", "postgresql+asyncpg://u@h/d"),
        ("postgresql+asyncpg://u@h/d", "postgresql+asyncpg://u@h/d"),
        ("sqlite+aiosqlite:///x.db", "sqlite+aiosqlite:///x.db"),
    ],
)
def test_urls_are_pointed_at_asyncpg(given: str, expected: str) -> None:
    assert async_url(given) == expected


async def test_migrations_match_the_table_definitions(engine: AsyncEngine) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import Connection

    from incidentpilot.adapters.postgres.tables import metadata

    def differences(connection: Connection) -> list[object]:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        return list(compare_metadata(context, metadata))

    async with engine.connect() as connection:
        assert await connection.run_sync(differences) == []


async def test_the_alembic_command_line_path_migrates_from_a_url(
    engine: AsyncEngine, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic import command

    from incidentpilot.adapters.postgres.engine import alembic_config

    await downgrade(engine)
    # Like `alembic upgrade head`: env.py opens its own engine (in its own event loop).
    await asyncio.to_thread(command.upgrade, alembic_config(services.database_url), "head")
    assert {"runs", "step_results"} <= await table_names(engine)

    monkeypatch.setenv("INCIDENTPILOT_DATABASE_URL", services.database_url)
    await asyncio.to_thread(command.downgrade, alembic_config(), "base")
    assert await table_names(engine) == {"alembic_version"}


def test_offline_mode_prints_the_sql(capsys: pytest.CaptureFixture[str]) -> None:
    from alembic import command

    from incidentpilot.adapters.postgres.engine import alembic_config

    command.upgrade(alembic_config("postgresql://u:p@localhost/d"), "head", sql=True)
    sql = capsys.readouterr().out
    assert "CREATE TABLE runs" in sql
    assert "CREATE TABLE step_results" in sql


def test_migrations_need_a_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from alembic import command

    from incidentpilot.adapters.postgres.engine import alembic_config

    monkeypatch.delenv("INCIDENTPILOT_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="set INCIDENTPILOT_DATABASE_URL"):
        command.upgrade(alembic_config(), "head", sql=True)


def test_the_alembic_cli_finds_the_migrations() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "history"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "0001" in result.stdout
    assert "Runs and step results" in result.stdout


async def test_outbox_checkpoint_and_expired_writer(engine: AsyncEngine) -> None:
    store = PostgresStateStore(engine)
    queue = InMemoryRunQueue()
    run = new_run(step("a"))
    await store.save_for_dispatch(run)  # process dies before enqueue
    await store.dispatch(queue)
    await store.dispatch(queue)
    assert list(queue.pending) == [run.id]
    first = await queue.claim(30, 0)
    assert first
    async with store.claim_scope(first, queue, 30):
        run = run.move_to(RunStatus.RUNNING)
        result = StepResult(output={"payload": "x" * 2000})
        await store.put_step_result(run.idempotency_key("a"), result)
        run = run.with_step("a", StepState(status=StepStatus.SUCCEEDED, output=result.output))
        await store.save_run(run)
        async with engine.connect() as conn:
            doc = await conn.scalar(select(runs.c.document).where(runs.c.id == run.id))
            assert doc
            assert "steps" not in doc  # the header only; each step has its own row (IP-36)
        assert await store.load_run(run.id) == run
        await queue.release(first)
        second = await queue.claim(30, 0)
        assert second
        async with store.claim_scope(second, queue, 30):
            await store.save_run(run.move_to(RunStatus.SUCCEEDED))
        with pytest.raises(StaleClaimError):
            await store.save_run(run)
        with pytest.raises(StaleClaimError):
            await store.put_step_result(run.idempotency_key("a"), result)
    assert await store.load_run(run.id) == run.move_to(RunStatus.SUCCEEDED)


# ---- incremental checkpoints in rows (IP-36) -------------------------------------------------


class Writes:
    """Counts the INSERT, UPDATE and DELETE statements an engine sends, by table."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.tables: list[str] = []
        event.listen(engine.sync_engine, "before_cursor_execute", self._seen)

    def _seen(self, _c: Any, _cur: Any, statement: str, _p: Any, _ctx: Any, _m: bool) -> None:
        words = statement.split()
        if words and words[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            table = words[2] if words[0].upper() in {"INSERT", "DELETE"} else words[1]
            self.tables.append(table)

    def reset(self) -> None:
        self.tables.clear()


def evidence_for(step_id: str, n: int) -> tuple[Evidence, ...]:
    return tuple(
        Evidence(id=f"log:{step_id}:{i}", source="loki", query="q", summary="s", observed_at=NOW)
        for i in range(n)
    )


async def test_a_checkpoint_writes_only_what_changed(engine: AsyncEngine) -> None:
    store = PostgresStateStore(engine)
    run = new_run(step("a"), step("b", "a"), step("c", "b")).move_to(RunStatus.RUNNING)
    done = StepState(status=StepStatus.SUCCEEDED, attempts=1, evidence=evidence_for("a", 3))
    run = run.with_step("a", done)
    await store.save_run(run)
    writes = Writes(engine)

    await store.save_run(run)
    assert writes.tables == []

    writes.reset()
    run = run.with_step("b", StepState(status=StepStatus.RUNNING, attempts=1))
    await store.save_run(run)
    assert writes.tables == ["run_steps", "run_findings", "run_evidence"]  # step b only
    assert await store.load_run(run.id) == run

    writes.reset()
    await store.save_run(run.move_to(RunStatus.SUCCEEDED))
    assert writes.tables == ["runs"]  # the header only


async def test_a_run_loaded_by_another_store_is_not_rewritten(engine: AsyncEngine) -> None:
    run = new_run(step("a"), step("b")).with_step(
        "a", StepState(status=StepStatus.SUCCEEDED, evidence=evidence_for("a", 5))
    )
    await PostgresStateStore(engine).save_run(run)
    resumed = PostgresStateStore(engine)
    loaded = await resumed.load_run(run.id)
    assert loaded == run
    writes = Writes(engine)
    await resumed.save_run(loaded.with_step("b", StepState(status=StepStatus.RUNNING)))
    assert "run_evidence" in writes.tables  # step b's (empty) items are replaced...
    assert writes.tables.count("run_steps") == 1  # ...but step a, with its evidence, is not


async def test_the_migration_moves_old_runs_into_rows_and_back(engine: AsyncEngine) -> None:
    await downgrade(engine, "0003")
    plain = new_run(step("a"), step("b", "a")).with_step(
        "a",
        StepState(status=StepStatus.SUCCEEDED, output={"x": 1}, evidence=evidence_for("a", 2)),
    )
    referenced = new_run(step("a")).move_to(RunStatus.RUNNING)
    result = StepResult(output={"payload": "y"}, evidence=evidence_for("a", 1))
    referenced = referenced.with_step(
        "a", StepState(status=StepStatus.SUCCEEDED, output=result.output, evidence=result.evidence)
    )
    old_doc = referenced.model_dump(mode="json")  # the IP-30 checkpoint layout
    for field in ("output", "findings", "evidence"):
        del old_doc["steps"]["a"][field]
    old_doc["result_refs"] = ["a"]
    async with engine.begin() as connection:
        for run, document in ((plain, plain.model_dump(mode="json")), (referenced, old_doc)):
            await connection.execute(
                insert(runs).values(id=run.id, status=run.status.value, document=document)
            )
        await connection.execute(
            insert(step_results).values(
                key=referenced.idempotency_key("a"), result=result.model_dump(mode="json")
            )
        )

    await migrate(engine)
    store = PostgresStateStore(engine)
    assert await store.load_run(plain.id) == plain
    assert await store.load_run(referenced.id) == referenced

    await downgrade(engine, "0003")
    async with engine.connect() as connection:
        restored = await connection.scalar(select(runs.c.document).where(runs.c.id == plain.id))
    assert Run.model_validate(restored) == plain


async def test_a_page_of_runs_takes_the_same_queries_as_one_run(engine: AsyncEngine) -> None:
    """The run history used to send four queries per run (ADR-0054)."""
    store = PostgresStateStore(engine)
    saved = [new_run(step("a"), step("b")) for _ in range(30)]
    for run in saved:
        await store.save_run(run)
    sent: list[str] = []

    def count(_c: object, _cur: object, statement: str, *_: object) -> None:
        sent.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    try:
        await store.load_runs([saved[0].id])
        one = len(sent)
        sent.clear()
        assert await store.load_runs([run.id for run in saved]) == saved
        assert len(sent) == one == 4
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count)
