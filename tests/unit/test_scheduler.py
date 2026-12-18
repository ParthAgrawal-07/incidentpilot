import asyncio
from decimal import Decimal

import pytest

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.events import RunEvent
from incidentpilot.domain.run import RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator import NonRetryableStepError, StepContext, UnknownActionError
from tests.support.orchestration import Recorder, harness, new_run, step


async def test_chain_runs_in_order_and_succeeds() -> None:
    h = harness()
    run = new_run(step("a"), step("b", "a"), step("c", "b"))
    done = await h.scheduler.execute(run)
    assert done.status is RunStatus.SUCCEEDED
    assert done.reason is None
    assert [s for s, _ in h.handler.calls] == ["a", "b", "c"]
    assert all(state.status is StepStatus.SUCCEEDED for state in done.steps.values())
    assert done.usage.steps == 3


async def test_events_follow_the_run() -> None:
    h = harness()
    await h.scheduler.execute(new_run(step("a"), step("b", "a")))
    assert h.sink.kinds() == [
        "run_started",
        "step_started",
        "step_finished",
        "step_started",
        "step_finished",
        "run_finished",
    ]


async def test_independent_steps_run_concurrently_up_to_the_limit() -> None:
    h = harness(Recorder(script={f"s{i}": [0.01] for i in range(6)}), concurrency=3)
    await h.scheduler.execute(new_run(*(step(f"s{i}") for i in range(6))))
    assert h.handler.peak == 3


async def test_concurrency_one_runs_steps_one_at_a_time() -> None:
    h = harness(Recorder(script={f"s{i}": [0.005] for i in range(4)}), concurrency=1)
    await h.scheduler.execute(new_run(*(step(f"s{i}") for i in range(4))))
    assert h.handler.peak == 1


async def test_handler_sees_its_dependencies_outputs() -> None:
    h = harness()
    await h.scheduler.execute(new_run(step("a"), step("b"), step("c", "a", "b")))
    ctx = next(c for c in h.handler.contexts if c.step.id == "c")
    assert ctx.upstream == {"a": {"step": "a", "attempt": 1}, "b": {"step": "b", "attempt": 1}}
    assert ctx.idempotency_key.endswith(":c")


async def test_failed_attempts_are_retried_with_backoff() -> None:
    boom = RuntimeError("flaky")
    h = harness(Recorder(script={"a": [boom, boom]}))
    done = await h.scheduler.execute(new_run(step("a", max_attempts=3)))
    assert done.status is RunStatus.SUCCEEDED
    assert done.steps["a"].attempts == 3
    assert h.sleeps == [0.5, 1.0]  # random 0.5 times ceilings 1 and 2
    retries = [e for e in h.sink.events if e.kind == "step_retrying"]
    assert [(e.attempt, e.error) for e in retries] == [
        (1, "RuntimeError: flaky"),
        (2, "RuntimeError: flaky"),
    ]


async def test_step_fails_after_its_last_attempt_and_dependents_are_skipped() -> None:
    h = harness(Recorder(script={"b": [ValueError("bad")] * 2}))
    run = new_run(step("a"), step("b", "a", max_attempts=2), step("c", "b"), step("d", "a"))
    done = await h.scheduler.execute(run)
    assert done.steps["b"].status is StepStatus.FAILED
    assert done.steps["b"].error == "ValueError: bad"
    assert done.steps["c"].status is StepStatus.SKIPPED
    assert done.steps["c"].error == "dependency did not succeed: b"
    assert done.status is RunStatus.PARTIAL
    assert done.reason == "failed: b; skipped: c"


async def test_run_fails_when_nothing_succeeds() -> None:
    h = harness(Recorder(script={"a": [NonRetryableStepError("no config")]}))
    done = await h.scheduler.execute(new_run(step("a"), step("b", "a")))
    assert done.status is RunStatus.FAILED
    assert done.reason == "failed: a; skipped: b"


async def test_non_retryable_error_is_not_retried() -> None:
    h = harness(Recorder(script={"a": [NonRetryableStepError("bad input")]}))
    done = await h.scheduler.execute(new_run(step("a", max_attempts=5)))
    assert h.handler.attempts_of("a") == 1
    assert done.steps["a"].error == "NonRetryableStepError: bad input"


async def test_slow_attempt_times_out_and_is_retried() -> None:
    h = harness(Recorder(script={"a": [5.0]}))
    done = await h.scheduler.execute(new_run(step("a", timeout_s=0.01, max_attempts=2)))
    assert done.status is RunStatus.SUCCEEDED
    assert done.steps["a"].attempts == 2
    retry = next(e for e in h.sink.events if e.kind == "step_retrying")
    assert retry.error == "TimeoutError: timed out after 0.01s"


async def test_stored_result_is_reused_instead_of_calling_the_handler() -> None:
    h = harness()
    run = new_run(step("a"), step("b", "a"))
    await h.store.put_step_result(run.idempotency_key("a"), StepResult(output={"cached": True}))
    done = await h.scheduler.execute(run)
    assert [s for s, _ in h.handler.calls] == ["b"]
    assert done.steps["a"].output == {"cached": True}
    finished = [e for e in h.sink.events if e.kind == "step_finished"]
    assert [e.reused for e in finished] == [True, False]


async def test_successful_results_are_stored_by_key() -> None:
    h = harness()
    run = new_run(step("a"))
    await h.scheduler.execute(run)
    assert h.store.results[run.idempotency_key("a")].output == {"step": "a", "attempt": 1}


async def test_resume_skips_finished_steps_and_restarts_interrupted_ones() -> None:
    h = harness()
    run = new_run(step("a"), step("b", "a"), step("c", "b"))
    saved = (
        run.move_to(RunStatus.RUNNING)
        .with_step("a", StepState(status=StepStatus.SUCCEEDED, attempts=1, output={"x": 1}))
        .with_step("b", StepState(status=StepStatus.RUNNING, attempts=1))
        .with_usage(Usage(steps=2, wall_s=3.0))
    )
    done = await h.scheduler.execute(saved)
    assert h.handler.calls == [("b", 2), ("c", 1)]
    assert done.status is RunStatus.SUCCEEDED
    assert done.usage.steps == 3  # b is not counted twice
    assert done.usage.wall_s == 3.0
    first = h.sink.events[0]
    assert first.kind == "run_started"
    assert first.resumed


async def test_step_budget_stops_new_steps_and_ends_partial() -> None:
    h = harness()
    run = new_run(step("a"), step("b", "a"), step("c", "b"), budget=Budget(max_steps=2))
    done = await h.scheduler.execute(run)
    assert [s for s, _ in h.handler.calls] == ["a", "b"]
    assert done.steps["c"].status is StepStatus.SKIPPED
    assert done.steps["c"].error == "steps budget exhausted"
    assert done.status is RunStatus.PARTIAL
    assert done.reason == "steps budget exhausted"


async def test_token_charge_past_the_limit_fails_the_step_and_stops_the_run() -> None:
    h = harness(Recorder(charge={"a": Usage(tokens=60), "b": Usage(tokens=60)}))
    run = new_run(step("a"), step("b", "a"), step("c", "b"), budget=Budget(max_tokens=100))
    done = await h.scheduler.execute(run)
    assert done.steps["b"].status is StepStatus.FAILED
    assert done.steps["b"].error == "tokens budget exhausted"
    assert h.handler.attempts_of("b") == 1
    assert done.steps["c"].status is StepStatus.SKIPPED
    assert (done.status, done.reason) == (RunStatus.PARTIAL, "tokens budget exhausted")
    assert done.usage.tokens == 120


async def test_cost_budget_exhausted_exactly_stops_the_next_step() -> None:
    usd = Usage(cost_usd=Decimal("0.025"))
    h = harness(Recorder(charge={"a": usd, "b": usd}))
    run = new_run(
        step("a"), step("b", "a"), step("c", "b"), budget=Budget(max_cost_usd=Decimal("0.05"))
    )
    done = await h.scheduler.execute(run)
    assert [s for s, _ in h.handler.calls] == ["a", "b"]
    assert (done.status, done.reason) == (RunStatus.PARTIAL, "cost budget exhausted")


async def test_wall_time_budget_stops_new_steps() -> None:
    h = harness()

    async def slow(ctx: StepContext) -> StepResult:
        h.monotonic.advance(40)
        return StepResult()

    h.scheduler.handlers["work"] = slow
    run = new_run(step("a"), step("b", "a"), step("c", "b"), budget=Budget(max_wall_s=60))
    done = await h.scheduler.execute(run)
    assert done.ids_in(StepStatus.SUCCEEDED) == {"a", "b"}
    assert done.reason == "wall_time budget exhausted"
    assert done.usage.wall_s == 80


async def test_a_run_whose_budget_ends_with_its_last_step_still_succeeds() -> None:
    h = harness()
    done = await h.scheduler.execute(new_run(step("a"), budget=Budget(max_steps=1)))
    assert (done.status, done.reason) == (RunStatus.SUCCEEDED, None)


async def test_unknown_action_is_refused_before_anything_runs() -> None:
    h = harness()
    with pytest.raises(UnknownActionError, match="nobody"):
        await h.scheduler.execute(new_run(step("a", action="nobody")))
    assert h.store.saves == 0


@pytest.mark.parametrize(
    "status",
    [RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.PARTIAL, RunStatus.WAITING_APPROVAL],
)
async def test_finished_or_waiting_runs_are_left_alone(status: RunStatus) -> None:
    h = harness()
    run = new_run(step("a")).model_copy(update={"status": status})
    assert await h.scheduler.execute(run) is run
    assert h.handler.calls == []


async def test_every_change_is_saved_and_the_last_save_is_the_result() -> None:
    h = harness()
    done = await h.scheduler.execute(new_run(step("a"), step("b", "a")))
    assert h.store.runs[done.id] == done
    assert h.store.saves >= 6  # start, 2 x (running, succeeded), finish


async def test_a_failing_event_sink_does_not_stop_the_run(caplog: pytest.LogCaptureFixture) -> None:
    h = harness()

    class Broken:
        async def publish(self, event: RunEvent) -> None:
            raise OSError("sink down")

    h.scheduler.events = Broken()
    done = await h.scheduler.execute(new_run(step("a")))
    assert done.status is RunStatus.SUCCEEDED
    assert "event sink failed" in caplog.text


async def test_store_failure_stops_the_run_and_cancels_running_steps() -> None:
    h = harness(Recorder(script={"slow": [5.0]}))
    original = h.store.put_step_result

    async def broken_put(key: str, result: StepResult) -> None:
        if key.endswith(":fast"):
            raise OSError("db down")
        await original(key, result)

    h.store.put_step_result = broken_put  # type: ignore[method-assign]
    with pytest.raises(OSError, match="db down"):
        await h.scheduler.execute(new_run(step("fast"), step("slow")))
    assert h.handler.running == 0


async def test_cancelled_execution_leaves_a_resumable_run() -> None:
    h = harness(Recorder(script={"b": [5.0]}))
    run = new_run(step("a"), step("b", "a"))
    task = asyncio.create_task(h.scheduler.execute(run))
    while h.handler.attempts_of("b") == 0:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    saved = h.store.runs[run.id]
    assert saved.status is RunStatus.RUNNING
    assert saved.steps["b"].status is StepStatus.RUNNING

    resumed = harness(store=h.store)
    done = await resumed.scheduler.execute(saved)
    assert done.status is RunStatus.SUCCEEDED
    assert resumed.handler.calls == [("b", 2)]


def test_concurrency_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        harness(concurrency=0)


# ---- join steps and steps added while running (IP-15) ------------------------------------------


async def test_a_join_step_runs_after_a_dependency_fails() -> None:
    h = harness(Recorder(script={"b": [ValueError("bad")]}))
    run = new_run(step("a"), step("b", max_attempts=1), step("review", "a", "b", join=True))
    done = await h.scheduler.execute(run)
    assert done.steps["b"].status is StepStatus.FAILED
    assert done.steps["review"].status is StepStatus.SUCCEEDED
    ctx = next(c for c in h.handler.contexts if c.step.id == "review")
    assert set(ctx.upstream_steps) == {"a", "b"}
    assert set(ctx.upstream_findings) == {"a"}  # only succeeded steps report findings
    assert done.status is RunStatus.PARTIAL


async def test_a_join_step_runs_after_its_dependencies_are_skipped() -> None:
    h = harness(Recorder(script={"a": [ValueError("bad")]}))
    run = new_run(step("a", max_attempts=1), step("b", "a"), step("review", "a", "b", join=True))
    done = await h.scheduler.execute(run)
    assert done.steps["b"].status is StepStatus.SKIPPED
    assert done.steps["review"].status is StepStatus.SUCCEEDED


class Extender:
    """Adds a follow-up step and a second review the first time ``review`` runs."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, ctx: StepContext) -> StepResult:
        self.calls.append(ctx.step.id)
        if ctx.step.id != "review":
            return StepResult(output={"step": ctx.step.id})
        follow = step("review-f1", "review")
        again = step("review-recheck", "review", "review-f1", join=True)
        return StepResult(output={"step": "review"}, new_steps=(follow, again))


async def test_steps_a_handler_adds_join_the_graph_and_run() -> None:
    extender = Extender()
    h = harness(handlers={"work": extender})
    done = await h.scheduler.execute(new_run(step("a"), step("review", "a", join=True)))
    assert extender.calls == ["a", "review", "review-f1", "review-recheck"]
    assert done.status is RunStatus.SUCCEEDED
    assert done.graph.ids == {"a", "review", "review-f1", "review-recheck"}
    added = [e for e in h.sink.events if e.kind == "steps_added"]
    assert [(e.step_id, e.added) for e in added] == [("review", ("review-f1", "review-recheck"))]


async def test_replaying_a_stored_result_does_not_add_its_steps_twice() -> None:
    extender = Extender()
    h = harness(handlers={"work": extender})
    first = await h.scheduler.execute(new_run(step("a"), step("review", "a", join=True)))
    # Run the same run again from the start: every result is reused from the store.
    again = harness(handlers={"work": Extender()}, store=h.store)
    fresh = first.model_copy(
        update={
            "status": RunStatus.PENDING,
            "steps": {k: StepState() for k in first.steps},
        }
    )
    done = await again.scheduler.execute(fresh)
    assert done.status is RunStatus.SUCCEEDED
    assert done.graph == first.graph
    assert [e.reused for e in again.sink.events if e.kind == "step_finished"] == [True] * 4
    assert [e for e in again.sink.events if e.kind == "steps_added"] == []


async def test_a_step_added_under_a_known_id_with_other_content_fails_the_step() -> None:
    async def clash(ctx: StepContext) -> StepResult:
        return StepResult(output={}, new_steps=(step("a", action="other"),))

    h = harness(handlers={"work": clash})
    done = await h.scheduler.execute(new_run(step("a"), step("b", "a")))
    assert done.steps["a"].status is StepStatus.FAILED
    assert done.steps["a"].error == (
        "could not add steps: DuplicateStepError: step id 'a' is used more than once"
    )
    assert done.steps["a"].attempts == 1
    assert h.store.results == {}  # a bad result is not kept for replay


async def test_a_stored_result_whose_steps_clash_fails_the_step() -> None:
    h = harness()
    run = new_run(step("a"))
    bad = StepResult(output={}, new_steps=(step("a", action="other"),))
    await h.store.put_step_result(run.idempotency_key("a"), bad)
    done = await h.scheduler.execute(run)
    assert done.steps["a"].status is StepStatus.FAILED
    assert h.handler.calls == []


async def test_restore_last_paid_step_when_budget_exhausted() -> None:
    h = harness()
    run = new_run(step("a"), budget=Budget(max_steps=1)).move_to(RunStatus.RUNNING)
    run = run.charge(Usage(steps=1)).with_step(
        "a", StepState(status=StepStatus.RUNNING, attempts=1)
    )
    await h.store.put_step_result(run.idempotency_key("a"), StepResult(output={"cached": True}))
    done = await h.scheduler.execute(run)
    assert done.status is RunStatus.SUCCEEDED
    assert done.steps["a"].output["cached"]
    assert not h.handler.calls
