"""Bytes a run's checkpoints write to Postgres, for runs of 2, 4, 8 and 16 steps (IP-36).

Drives the real ``DagScheduler`` and ``PostgresStateStore`` against a throwaway Postgres
(Testcontainers, so Docker must be running). Each run is a chain of steps; each step returns
60 evidence items with 250-character summaries and two findings, the shape the repository
review measured. Every INSERT, UPDATE and DELETE the store sends is counted by the size of its
parameters, so the numbers compare layouts, not Postgres's own storage.

    uv run python -m tools.measure_checkpoints            # prints a Markdown table
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import JsonValue
from sqlalchemy import event
from testcontainers.community.postgres import PostgresContainer

from incidentpilot.adapters.clock import FixedClock
from incidentpilot.adapters.memory import InMemoryEventSink, InMemoryRunQueue
from incidentpilot.adapters.postgres import PostgresStateStore
from incidentpilot.adapters.postgres.engine import create_engine, downgrade, migrate
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import Run, StepResult
from incidentpilot.orchestrator import DagScheduler, StepContext

IMAGE = "pgvector/pgvector:pg16"
T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
ALERT: dict[str, JsonValue] = {
    "name": "HighErrorRate",
    "service": "payments",
    "summary": "5xx above 5%",
}
EVIDENCE_PER_STEP = 60
SUMMARY = "x" * 250


async def step(ctx: StepContext) -> StepResult:
    evidence = tuple(
        Evidence(
            id=f"log:{ctx.step.id}:{i}",
            source="loki",
            query='{service="payments"}',
            summary=SUMMARY,
            observed_at=T0 + timedelta(seconds=i),
        )
        for i in range(EVIDENCE_PER_STEP)
    )
    findings = tuple(
        Finding(
            step_id=ctx.step.id,
            claim=f"claim {n} of {ctx.step.id}",
            service="payments",
            category=RootCauseCategory.DATABASE,
            confidence=0.7,
            evidence=evidence[n : n + 3],
        )
        for n in range(2)
    )
    return StepResult(output={"summary": "done"}, findings=findings, evidence=evidence)


def chain(length: int) -> TaskGraph:
    steps = [
        Step(
            id=f"s{i}",
            action="investigate",
            inputs={"service": "payments", "question": "why?", "alert": ALERT},
            depends_on=frozenset({f"s{i - 1}"}) if i else frozenset(),
        )
        for i in range(length)
    ]
    return TaskGraph.of(*steps)


async def measure(url: str, length: int) -> tuple[int, int, int]:
    """(statements, bytes written, final run size in bytes) for one run of ``length`` steps."""
    engine = create_engine(url)
    await downgrade(engine)  # an empty schema for every run length
    await migrate(engine)
    written = {"statements": 0, "bytes": 0}

    def count(_c: Any, _cur: Any, statement: str, params: Any, _ctx: Any, _many: bool) -> None:
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            written["statements"] += 1
            written["bytes"] += len(str(params))

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    store = PostgresStateStore(engine)
    queue = InMemoryRunQueue()
    run = Run.create(chain(length), created_at=T0)
    await store.save_for_dispatch(run)
    await store.dispatch(queue, run.id)
    claim = await queue.claim(60.0, 0.0)
    if claim is None:  # pragma: no cover - just enqueued
        msg = "nothing to claim"
        raise RuntimeError(msg)
    scheduler = DagScheduler({"investigate": step}, store, InMemoryEventSink(), FixedClock(T0))
    async with store.claim_scope(claim, queue, 60.0):
        finished = await scheduler.execute(run)
    await engine.dispose()
    return written["statements"], written["bytes"], len(finished.model_dump_json())


async def main() -> None:
    with PostgresContainer(IMAGE, driver=None) as postgres:
        url = postgres.get_connection_url()
        print("| Steps | Statements | Bytes written | Final run | Written / final |")
        print("| ---: | ---: | ---: | ---: | ---: |")
        for length in (2, 4, 8, 16):
            statements, written, final = await measure(url, length)
            print(
                f"| {length} | {statements} | {written / 1024:,.0f} KB | {final / 1024:,.0f} KB "
                f"| {written / final:.1f}x |"
            )


if __name__ == "__main__":
    asyncio.run(main())
