"""Stress test of the scheduler alone, in process: thousands of steps, many failures.

Needs no stack, but is marked ``stress`` so it runs with the other stress tests
(``make test-stress``), not on every commit. Checks that nothing is lost or run twice, the
concurrency limit holds, and the scheduler's own overhead per step stays small.
"""

import asyncio
import random
import time

import pytest

from incidentpilot.domain.run import RunStatus, StepResult, StepStatus
from incidentpilot.orchestrator import StepContext
from tests.support.orchestration import harness, layered, new_run

pytestmark = [pytest.mark.stress, pytest.mark.timeout(300)]

WIDTH, DEPTH, LIMIT = 100, 50, 16  # 5000 steps; each layer waits for the whole layer before


async def test_five_thousand_steps_with_failures_and_retries() -> None:
    rng = random.Random(7)
    flaky = {s.id for s in layered(WIDTH, DEPTH) if rng.random() < 0.2}
    calls: dict[str, int] = {}
    running = peak = 0

    async def handler(ctx: StepContext) -> StepResult:
        nonlocal running, peak
        calls[ctx.step.id] = calls.get(ctx.step.id, 0) + 1
        running += 1
        peak = max(peak, running)
        try:
            await asyncio.sleep(0)
            if ctx.step.id in flaky and ctx.attempt == 1:
                raise RuntimeError("transient")
            return StepResult(output={"n": ctx.attempt})
        finally:
            running -= 1

    h = harness(handlers={"work": handler}, concurrency=LIMIT)
    run = new_run(*layered(WIDTH, DEPTH))
    started = time.perf_counter()
    done = await h.scheduler.execute(run)
    seconds = time.perf_counter() - started

    assert done.status is RunStatus.SUCCEEDED
    assert done.ids_in(StepStatus.SUCCEEDED) == run.graph.ids
    assert peak <= LIMIT
    assert all(calls[s] == (2 if s in flaky else 1) for s in run.graph.ids)
    per_step_ms = seconds / len(run.graph.ids) * 1000
    print(f"\n{len(run.graph.ids)} steps in {seconds:.2f}s ({per_step_ms:.2f} ms per step)")
    assert per_step_ms < 2
