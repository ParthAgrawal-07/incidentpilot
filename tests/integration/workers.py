"""Step handlers for the worker integration tests, shared by the test and its child process.

Every call is counted in Redis, so the tests can see how often each step really ran, and by
which process, even across a crash.
"""

from __future__ import annotations

import asyncio
import os

from redis.asyncio import Redis

from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator import StepContext, StepHandler


def counting_handlers(redis: Redis, worker: str = "") -> dict[str, StepHandler]:
    """One action, ``count``. A step with inputs ``hang_first: true`` hangs on its first call."""

    async def count(ctx: StepContext) -> StepResult:
        calls = await redis.incr(f"calls:{ctx.idempotency_key}")
        await redis.rpush(f"pids:{ctx.step.id}", os.getpid())
        if worker:
            await redis.sadd(f"owners:{ctx.run_id}", worker)
        if ctx.step.inputs.get("hang_first") and calls == 1:
            await redis.set("hanging", ctx.step.id)
            await asyncio.sleep(3600)
        await asyncio.sleep(0.01)
        return StepResult(output={"step": ctx.step.id, "pid": os.getpid()})

    return {"count": count}
