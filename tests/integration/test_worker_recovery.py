"""Workers on real Postgres and Redis: a killed worker's run resumes elsewhere (IP-8)."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID

from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres import PostgresStateStore
from incidentpilot.adapters.redis_queue import RedisRunQueue
from incidentpilot.bootstrap import worker_runtime
from incidentpilot.config import Settings
from incidentpilot.domain.run import Run, RunStatus, StepStatus
from tests.integration.conftest import Services
from tests.integration.workers import counting_handlers
from tests.support.orchestration import new_run, step

REPO_ROOT = Path(__file__).resolve().parents[2]
LEASE_S = 1.0


def settings_for(services: Services) -> Settings:
    return Settings(
        database_url=SecretStr(services.database_url),
        redis_url=SecretStr(services.redis_url),
        lease_ttl_s=LEASE_S,
    )


async def eventually[T](
    probe: Callable[[], Awaitable[T | None]], what: str, timeout_s: float = 30
) -> T:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if (value := await probe()) is not None:
            return value
        await asyncio.sleep(0.05)
    msg = f"timed out waiting for {what}"
    raise AssertionError(msg)


async def counts(redis: Redis, run: Run) -> dict[str, int]:
    keys = [f"calls:{run.idempotency_key(s.id)}" for s in run.graph.steps]
    values = await redis.mget(keys)
    return {s.id: int(v or 0) for s, v in zip(run.graph.steps, values, strict=True)}


async def test_a_killed_worker_resumes_from_the_last_checkpoint(
    services: Services, engine: AsyncEngine, redis: Redis
) -> None:
    run = new_run(
        step("metrics", action="count"),
        step("logs", "metrics", action="count", inputs={"hang_first": True}),
        step("report", "logs", action="count"),
        step("deploys", action="count"),
    )
    store = PostgresStateStore(engine)
    await store.save_run(run)
    await RedisRunQueue(redis).enqueue(run.id)

    env = {
        **os.environ,
        "INCIDENTPILOT_DATABASE_URL": services.database_url,
        "INCIDENTPILOT_REDIS_URL": services.redis_url,
        "INCIDENTPILOT_LEASE_TTL_S": str(LEASE_S),
    }
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.integration.crash_worker"], cwd=REPO_ROOT, env=env
    )
    try:

        async def mid_run() -> Run | None:
            # Look at the flag first: the step's RUNNING state is saved before its handler
            # sets it, so a run loaded after seeing the flag always shows the step running.
            if await redis.get("hanging") != b"logs":
                return None
            saved = await store.load_run(run.id)
            if saved is None:
                return None
            done = saved.steps["metrics"].status is saved.steps["deploys"].status
            return saved if done and saved.steps["deploys"].status is StepStatus.SUCCEEDED else None

        checkpoint = await eventually(mid_run, "the worker to hang in the middle of the run")
        assert checkpoint.status is RunStatus.RUNNING
        assert checkpoint.steps["logs"].status is StepStatus.RUNNING
        assert checkpoint.steps["report"].status is StepStatus.PENDING
    finally:
        child.send_signal(signal.SIGKILL)
        child.wait(timeout=30)
    assert child.returncode == -signal.SIGKILL

    async with worker_runtime(counting_handlers(redis), settings_for(services)) as worker:

        async def resumed() -> Run | None:
            await worker.queue.recover()
            return await worker.run_once()

        finished = await eventually(resumed, "a new worker to resume the run")

    assert finished.id == run.id
    assert finished.status is RunStatus.SUCCEEDED
    assert await store.load_run(run.id) == finished
    # Steps finished before the crash were not run again; the interrupted one ran twice.
    assert await counts(redis, run) == {"metrics": 1, "logs": 2, "report": 1, "deploys": 1}
    pids = {key: await redis.lrange(f"pids:{key}", 0, -1) for key in ("metrics", "report")}
    assert pids["metrics"] == [str(child.pid).encode()]
    assert pids["report"] == [str(os.getpid()).encode()]


async def test_two_workers_share_runs_and_never_run_one_twice(
    services: Services, engine: AsyncEngine, redis: Redis
) -> None:
    runs = [
        new_run(
            step("a", action="count"), step("b", "a", action="count"), step("c", action="count")
        )
        for _ in range(12)
    ]
    store = PostgresStateStore(engine)
    queue = RedisRunQueue(redis)
    for run in runs:
        await store.save_run(run)
        await queue.enqueue(run.id)
    for run in runs[:4]:
        await queue.enqueue(run.id)  # queued twice on purpose

    stop = asyncio.Event()
    settings = settings_for(services)

    async def all_finished() -> bool | None:
        loaded = [await store.load_run(run.id) for run in runs]
        return True if all(r is not None and r.is_terminal for r in loaded) else None

    async with (
        worker_runtime(counting_handlers(redis, "one"), settings) as one,
        worker_runtime(counting_handlers(redis, "two"), settings) as two,
    ):
        one.wait_s = two.wait_s = 0.1
        workers = asyncio.gather(one.run_forever(stop), two.run_forever(stop))
        await eventually(all_finished, "every run to finish")
        stop.set()
        done_one, done_two = await workers

    # A copy queued twice is handed out again after the first finishes (at-least-once). The
    # worker then sees a finished run and returns it without running a step: counts stay 1.
    assert len(runs) <= done_one + done_two <= len(runs) + 4
    assert done_one > 0
    assert done_two > 0
    for run in runs:
        saved = await store.load_run(run.id)
        assert saved is not None
        assert saved.status is RunStatus.SUCCEEDED
        assert set((await counts(redis, run)).values()) == {1}
        owners = await redis.smembers(f"owners:{run.id}")
        assert len(owners) == 1, f"run {run.id} ran on {owners}"


async def test_a_queued_id_with_no_saved_run_is_dropped(
    services: Services, engine: AsyncEngine, redis: Redis
) -> None:
    ghost = UUID(int=7)
    await RedisRunQueue(redis).enqueue(ghost)
    async with worker_runtime(counting_handlers(redis), settings_for(services)) as worker:
        assert await worker.run_once() is None
        assert await worker.queue.claim(LEASE_S, wait_s=0) is None
