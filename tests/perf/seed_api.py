"""Puts finished runs in the deploy's database for the API load test, and prints their ids.

Runs inside the api container (`make test-load-api`), so it uses the installed package only. Each
run is about as large as a real one: six steps, three findings each, eight observations a finding.
"""

import asyncio
from datetime import UTC, datetime, timedelta

from pydantic import JsonValue

from incidentpilot.adapters.postgres import create_engine
from incidentpilot.adapters.postgres.state_store import PostgresStateStore
from incidentpilot.adapters.redis_client import redis_client
from incidentpilot.bootstrap import event_log
from incidentpilot.config import Settings
from incidentpilot.domain.events import RunFinished
from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.run import Run, RunStatus, StepState, StepStatus

RUNS, STEPS, FINDINGS, OBSERVATIONS = 20, 6, 3, 8


def finished_run(now: datetime) -> Run:
    alert = Alert(
        name="HighErrorRate", service="payments", severity=Severity.CRITICAL, starts_at=now
    )
    inputs: dict[str, JsonValue] = {"service": "payments", "alert": alert.model_dump(mode="json")}
    steps = [Step(id=f"logs-{n}", action="logs", inputs=inputs) for n in range(STEPS)]
    run = Run.create(TaskGraph.of(*steps), created_at=now).move_to(RunStatus.RUNNING)
    for step in steps:
        findings = tuple(
            Finding(
                step_id=step.id,
                claim=f"payments refuses charges because of a wrong fee ({step.id}, {n})",
                service="payments",
                confidence=0.8,
                evidence=tuple(
                    Evidence(
                        id=f"log:{step.id}-{n}-{item}",
                        source="loki",
                        query='{service="payments"} |= "error"',
                        summary="payments: unhandled error: fee_percent must not be negative " * 4,
                        observed_at=now + timedelta(seconds=item),
                    )
                    for item in range(OBSERVATIONS)
                ),
            )
            for n in range(FINDINGS)
        )
        evidence = tuple(item for finding in findings for item in finding.evidence)
        state = StepState(
            status=StepStatus.SUCCEEDED, attempts=1, findings=findings, evidence=evidence
        )
        run = run.with_step(step.id, state)
    return run.move_to(RunStatus.SUCCEEDED)


async def main() -> None:
    settings = Settings()
    url = settings.database_url
    if url is None:
        raise SystemExit("INCIDENTPILOT_DATABASE_URL is not set")
    engine = create_engine(url.get_secret_value(), pool_size=1)
    redis = redis_client(settings.redis_url.get_secret_value())
    try:
        store = PostgresStateStore(engine)
        runs = [finished_run(datetime.now(UTC)) for _ in range(RUNS)]
        for run in runs:
            await store.save_run(run)
            await event_log(redis, settings).publish(
                RunFinished(
                    run_id=run.id,
                    at=run.created_at,
                    status=run.status,
                    reason=None,
                    usage=run.usage,
                )
            )
        print(",".join(str(run.id) for run in runs))
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
