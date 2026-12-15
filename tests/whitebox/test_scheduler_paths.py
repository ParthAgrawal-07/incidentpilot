"""White-box: scheduler branches that the acceptance criteria do not name one by one.

- a step launched before the budget ran out, but still waiting for a free slot, is skipped;
- a retry that would start after the budget ran out fails the step instead;
- a step interrupted mid-attempt keeps its attempt count when the run resumes;
- the summary reason lists failed and skipped steps in id order.
"""

from incidentpilot.adapters.memory import InMemoryStateStore
from incidentpilot.domain.budget import Budget
from incidentpilot.domain.run import RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator import StepContext
from tests.support.orchestration import Recorder, harness, new_run, step


async def test_step_waiting_for_a_slot_is_skipped_once_the_budget_is_gone() -> None:
    h = harness(concurrency=1)
    done = await h.scheduler.execute(new_run(step("a"), step("b"), budget=Budget(max_steps=1)))
    assert h.handler.calls == [("a", 1)]
    assert done.steps["b"].status is StepStatus.SKIPPED
    assert done.steps["b"].error == "steps budget exhausted"
    assert done.reason == "steps budget exhausted"


async def test_retry_after_the_budget_ran_out_fails_the_step() -> None:
    h = harness()

    async def slow_failure(ctx: StepContext) -> StepResult:
        h.monotonic.advance(100)
        raise RuntimeError("upstream 503")

    h.scheduler.handlers["work"] = slow_failure
    done = await h.scheduler.execute(
        new_run(step("a", max_attempts=3), budget=Budget(max_wall_s=50))
    )
    assert done.steps["a"].status is StepStatus.FAILED
    assert done.steps["a"].attempts == 1
    assert done.steps["a"].error == "wall_time budget exhausted before retry"
    assert (done.status, done.reason) == (RunStatus.FAILED, "wall_time budget exhausted")


async def test_attempt_timeout_is_cut_to_the_wall_time_left() -> None:
    h = harness(Recorder(script={"a": [5.0]}))
    h.monotonic.advance(0)
    run = new_run(step("a", timeout_s=60, max_attempts=1), budget=Budget(max_wall_s=0.02))
    done = await h.scheduler.execute(run)
    assert done.steps["a"].error == "TimeoutError: timed out after 0.02s"


async def test_interrupted_step_keeps_its_attempt_count_on_resume() -> None:
    store = InMemoryStateStore()
    h = harness(Recorder(script={"a": [RuntimeError("x")] * 5}), store=store)
    run = new_run(step("a", max_attempts=3))
    saved = run.move_to(RunStatus.RUNNING).with_step(
        "a", StepState(status=StepStatus.RUNNING, attempts=2)
    )
    done = await h.scheduler.execute(saved)
    assert h.handler.calls == [("a", 3)]
    assert done.steps["a"].attempts == 3


async def test_summary_lists_failed_then_skipped_in_id_order() -> None:
    bad = RuntimeError("x")
    h = harness(Recorder(script={"z": [bad], "y": [bad]}))
    run = new_run(
        step("ok"),
        step("z", max_attempts=1),
        step("y", max_attempts=1),
        step("b", "z"),
        step("a", "y"),
    )
    done = await h.scheduler.execute(run)
    assert done.reason == "failed: y, z; skipped: a, b"


async def test_in_memory_store_keeps_the_first_result_and_loads_runs() -> None:
    store = InMemoryStateStore()
    await store.put_step_result("k", StepResult(output={"n": 1}))
    await store.put_step_result("k", StepResult(output={"n": 2}))
    assert store.results["k"].output == {"n": 1}
    run = new_run(step("a"))
    assert await store.load_run(run.id) is None
    await store.save_run(run)
    assert await store.load_run(run.id) == run
