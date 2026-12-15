"""White-box: details of the scheduler's output that later stories and operators rely on.

Each test pins one value the code builds (an error message, an event field, a context field)
so a change to it is a deliberate decision, not an accident. Written against the mutants
mutmut found surviving.
"""

import asyncio
import logging
from uuid import uuid4

import pytest

from incidentpilot.domain.budget import Budget, BudgetExceededError, Usage
from incidentpilot.domain.events import RunEvent, RunFinished, StepSkipped
from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator import (
    BudgetTracker,
    DagScheduler,
    RetryPolicy,
    StepContext,
    UnknownActionError,
)
from tests.support.orchestration import NOW, FixedClock, ManualMonotonic, harness, new_run, step


def test_default_concurrency_is_four() -> None:
    h = harness()
    scheduler = DagScheduler({}, h.store, h.sink, FixedClock())
    assert scheduler.concurrency == 4
    assert scheduler.retry == RetryPolicy()


def test_error_messages() -> None:
    with pytest.raises(ValueError, match=r"^concurrency must be at least 1$"):
        DagScheduler({}, harness().store, harness().sink, FixedClock(), concurrency=0)
    with pytest.raises(ValueError, match=r"^delays cannot be negative$"):
        RetryPolicy(base_delay_s=-1)
    with pytest.raises(ValueError, match=r"^multiplier must be at least 1$"):
        RetryPolicy(multiplier=0)
    with pytest.raises(ValueError, match=r"^attempts are counted from 1$"):
        RetryPolicy().ceiling(0)
    err = UnknownActionError({"b", "a"})
    assert str(err) == "no handler for action(s): a, b"
    assert err.actions == {"a", "b"}


def test_budget_error_reports_the_usage_at_the_time() -> None:
    tracker = BudgetTracker(Budget(max_tokens=5), Usage(), ManualMonotonic())
    with pytest.raises(BudgetExceededError) as err:
        tracker.charge(Usage(tokens=9))
    assert err.value.usage == Usage(tokens=9)


async def test_a_ready_step_starts_while_an_unrelated_slow_step_still_runs() -> None:
    log: list[str] = []

    async def handler(ctx: StepContext) -> StepResult:
        log.append(f"start {ctx.step.id}")
        await asyncio.sleep(0.05 if ctx.step.id == "slow" else 0)
        log.append(f"end {ctx.step.id}")
        return StepResult()

    h = harness(handlers={"work": handler})
    await h.scheduler.execute(new_run(step("fast"), step("slow"), step("next", "fast")))
    assert log.index("start next") < log.index("end slow")


async def test_context_carries_run_and_incident_ids() -> None:
    h = harness()
    incident = uuid4()
    run = Run.create(new_run(step("a")).graph, created_at=NOW, incident_id=incident)
    await h.scheduler.execute(run)
    ctx = h.handler.contexts[0]
    assert (ctx.run_id, ctx.incident_id, ctx.attempt) == (run.id, incident, 1)


async def test_findings_from_the_handler_are_kept() -> None:
    evidence = Evidence(source="loki", query="q", summary="s", observed_at=NOW)
    finding = Finding(step_id="a", claim="c", confidence=0.4, evidence=(evidence,))

    async def handler(ctx: StepContext) -> StepResult:
        return StepResult(findings=(finding,))

    h = harness(handlers={"work": handler})
    done = await h.scheduler.execute(new_run(step("a")))
    assert done.findings() == (finding,)


async def test_skipped_step_keeps_its_attempts_and_announces_why() -> None:
    h = harness()
    run = new_run(step("a"), step("b", "a"), budget=Budget(max_steps=2))
    saved = (
        run.move_to(RunStatus.RUNNING)
        .with_step("a", StepState(status=StepStatus.SUCCEEDED, attempts=1))
        .with_step("b", StepState(status=StepStatus.RUNNING, attempts=1))
        .with_usage(Usage(steps=2))
    )
    done = await h.scheduler.execute(saved)
    assert done.steps["b"] == StepState(
        status=StepStatus.SKIPPED, attempts=1, error="steps budget exhausted"
    )
    skipped = [e for e in h.sink.events if isinstance(e, StepSkipped)]
    assert [(e.step_id, e.reason) for e in skipped] == [("b", "steps budget exhausted")]


async def test_skip_reason_lists_every_blocking_dependency() -> None:
    h = harness()

    async def fail(ctx: StepContext) -> StepResult:
        raise RuntimeError

    h.scheduler.handlers["work"] = fail
    done = await h.scheduler.execute(
        new_run(step("a", max_attempts=1), step("b", max_attempts=1), step("c", "a", "b"))
    )
    assert done.steps["c"].error == "dependency did not succeed: a, b"
    assert done.steps["a"].error == "RuntimeError"


async def test_run_finished_event_carries_status_reason_and_usage() -> None:
    h = harness()
    done = await h.scheduler.execute(new_run(step("a"), step("b", "a"), budget=Budget(max_steps=1)))
    last = h.sink.events[-1]
    assert isinstance(last, RunFinished)
    assert (last.status, last.reason, last.usage) == (done.status, done.reason, done.usage)
    assert last.reason == "steps budget exhausted"


async def test_failing_sink_is_logged_with_the_event_kind(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        async def publish(self, event: RunEvent) -> None:
            raise OSError

    h = harness()
    h.scheduler.events = Broken()
    with caplog.at_level(logging.ERROR):
        await h.scheduler.execute(new_run(step("a")))
    assert "event sink failed on run_started; the run goes on" in caplog.messages
