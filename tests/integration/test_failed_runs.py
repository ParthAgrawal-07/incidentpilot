"""Failed runs on real Postgres and Redis: listed, and started again once (ADR-0065)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.audit import PostgresAuditLog
from incidentpilot.adapters.postgres.state_store import PostgresStateStore
from incidentpilot.bootstrap import failed_runs
from incidentpilot.config import Settings
from incidentpilot.domain.memory import alert_of
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import planning_graph
from incidentpilot.domain.run import Run, RunStatus
from tests.integration.conftest import Services

pytestmark = pytest.mark.integration


async def test_a_failed_run_is_listed_and_started_again_once(
    engine: AsyncEngine, redis: Redis, services: Services
) -> None:
    now = datetime.now(UTC)
    alert = Alert(name="HighLatency", service="orders", severity=Severity.WARNING, starts_at=now)
    store = PostgresStateStore(engine)
    going = Run.create(planning_graph(alert), created_at=now).move_to(RunStatus.RUNNING)
    failed = Run.create(planning_graph(alert), created_at=now).move_to(RunStatus.RUNNING)
    failed = failed.move_to(RunStatus.FAILED, "worker failure: OSError")
    for run in (going, failed):
        await store.save_run(run)
    settings = Settings(
        _env_file=None,
        database_url=SecretStr(services.database_url),
        redis_url=SecretStr(services.redis_url),
    )

    assert await failed_runs(settings=settings) == [failed]
    with pytest.raises(LookupError, match="is not a failed run"):
        await failed_runs(going.id, settings)
    hidden = Run.create(planning_graph(alert, private=True), created_at=now)
    hidden = hidden.move_to(RunStatus.RUNNING).move_to(RunStatus.FAILED, "worker failure")
    await store.save_run(hidden)
    with pytest.raises(LookupError, match="only the person who started it"):
        await failed_runs(hidden.id, settings)
    [first] = await failed_runs(failed.id, settings)
    [second] = await failed_runs(failed.id, settings)

    assert first.id == second.id != failed.id
    assert first.status is RunStatus.PENDING
    assert alert_of(first) == alert
    assert await redis.llen("incidentpilot:runs:pending") == 1
    [event] = await PostgresAuditLog(engine).recent(10)
    assert (event.actor, event.target) == ("command line", f"run:{first.id}")
