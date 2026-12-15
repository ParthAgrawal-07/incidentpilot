"""Black-box: the DAG scheduler, tested from the IP-7 acceptance criteria alone.

1. Ready steps run concurrently, bounded by a configurable limit.
2. Per-step timeout; retries with exponential backoff and jitter; idempotent by key.
3. A budget (tokens, cost, steps, wall time) stops new steps and ends the run PARTIAL with a
   reason.
4. Step started, finished and failed events reach the event sink.
Techniques: one test per criterion clause, equivalence classes of the concurrency limit
(1, between, at least the width) and one class per budget limit.
"""

import pytest

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.run import RunStatus, StepStatus
from tests.support.orchestration import Recorder, cost, harness, new_run, step

WIDE = [step(f"w{i}") for i in range(8)]
PAUSE = {f"w{i}": [0.01] for i in range(8)}


@pytest.mark.parametrize(("limit", "expected_peak"), [(1, 1), (3, 3), (8, 8), (20, 8)])
async def test_ready_steps_run_concurrently_within_the_limit(
    limit: int, expected_peak: int
) -> None:
    h = harness(Recorder(script=PAUSE), concurrency=limit)
    await h.scheduler.execute(new_run(*WIDE))
    assert h.handler.peak == expected_peak


async def test_a_step_does_not_start_before_its_dependencies_finish() -> None:
    h = harness(Recorder(script={"a": [0.01], "b": [0.01]}), concurrency=8)
    await h.scheduler.execute(new_run(step("a"), step("b"), step("c", "a", "b")))
    assert h.handler.calls[-1] == ("c", 1)


async def test_an_attempt_longer_than_the_step_timeout_is_stopped() -> None:
    h = harness(Recorder(script={"a": [10.0]}))
    done = await h.scheduler.execute(new_run(step("a", timeout_s=0.02, max_attempts=1)))
    assert done.steps["a"].status is StepStatus.FAILED
    assert "timed out" in (done.steps["a"].error or "")


async def test_backoff_grows_exponentially_with_jitter() -> None:
    errors: list[BaseException | float | None] = [RuntimeError("x")] * 4
    h = harness(Recorder(script={"a": errors}), random=lambda: 0.999)
    await h.scheduler.execute(new_run(step("a", max_attempts=5)))
    # Ceilings 1, 2, 4, 8 s (base 1, multiplier 2, cap 8), scaled by the random draw.
    assert h.sleeps == pytest.approx([0.999, 1.998, 3.996, 7.992])


async def test_jitter_can_make_a_retry_immediate() -> None:
    h = harness(Recorder(script={"a": [RuntimeError("x")]}), random=lambda: 0.0)
    await h.scheduler.execute(new_run(step("a")))
    assert h.sleeps == [0.0]


async def test_running_the_same_run_twice_does_not_repeat_finished_steps() -> None:
    h = harness()
    run = new_run(step("a"), step("b", "a"))
    await h.scheduler.execute(run)
    again = await h.scheduler.execute(run)  # e.g. a second worker picked up the same run
    assert again.status is RunStatus.SUCCEEDED
    assert h.handler.calls == [("a", 1), ("b", 1)]


@pytest.mark.parametrize(
    ("budget", "charge", "reason"),
    [
        (Budget(max_tokens=100), Usage(tokens=50), "tokens budget exhausted"),
        (Budget(max_cost_usd=cost("0.02").cost_usd), cost("0.01"), "cost budget exhausted"),
        (Budget(max_steps=2), Usage(), "steps budget exhausted"),
    ],
)
async def test_budget_stops_new_steps_and_the_run_ends_partial_with_a_reason(
    budget: Budget, charge: Usage, reason: str
) -> None:
    chain = [step("a"), step("b", "a"), step("c", "b"), step("d", "c")]
    h = harness(Recorder(charge={s.id: charge for s in chain}))
    done = await h.scheduler.execute(new_run(*chain, budget=budget))
    assert done.status is RunStatus.PARTIAL
    assert done.reason == reason
    assert done.steps["d"].status is StepStatus.SKIPPED


async def test_events_reach_the_sink_for_started_finished_and_failed() -> None:
    h = harness(Recorder(script={"b": [ValueError("x")]}))
    await h.scheduler.execute(new_run(step("a"), step("b", max_attempts=1)))
    kinds = h.sink.kinds()
    assert {"step_started", "step_finished", "step_failed"} <= set(kinds)
    assert kinds[0] == "run_started"
    assert kinds[-1] == "run_finished"
