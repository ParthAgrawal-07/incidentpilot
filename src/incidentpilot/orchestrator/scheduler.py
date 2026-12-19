"""Async DAG scheduler: runs a task graph's steps in parallel, safely.

- Ready steps run concurrently, at most ``concurrency`` at a time (an asyncio.Semaphore).
- Each attempt has a timeout (the step's own, cut to the wall time left in the budget).
- A failed attempt is retried with exponential backoff and full jitter, up to the step's
  ``max_attempts``. ``NonRetryableStepError`` and budget errors are not retried.
- A finished step's result is stored under its idempotency key before the run is saved, so a
  retry or a resumed worker reuses it instead of calling the handler again.
- Once a budget limit has no room left, no new step starts; what is left is skipped and the run
  ends PARTIAL (or FAILED if nothing succeeded) with the limit as its reason.
- A step may add steps to the graph (``StepResult.new_steps``); they are added when it succeeds
  and run like any other. A ``join`` step starts once its dependencies have all finished,
  whether they succeeded or not.
- Every change is saved to the StateStore and announced to the EventSink.
"""

from __future__ import annotations

import asyncio
import logging
import random as random_module
import time
from collections.abc import Awaitable, Callable, Mapping

from incidentpilot.domain.budget import BudgetExceededError, BudgetLimit, Usage
from incidentpilot.domain.events import (
    ApprovalRequested,
    RunEvent,
    RunFinished,
    RunStarted,
    StepFailed,
    StepFinished,
    StepRetrying,
    StepsAdded,
    StepSkipped,
    StepStarted,
)
from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.graph import GraphError, Step
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.event_sink import EventSink
from incidentpilot.domain.ports.state_store import StateStore
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import (
    NonRetryableStepError,
    StepContext,
    StepHandler,
    UnknownActionError,
)
from incidentpilot.orchestrator.retry import RetryPolicy
from incidentpilot.orchestrator.tracing import run_span

logger = logging.getLogger(__name__)


class DagScheduler:
    """Executes runs. Handlers are looked up by each step's ``action``."""

    def __init__(
        self,
        handlers: Mapping[str, StepHandler],
        store: StateStore,
        events: EventSink,
        clock: Clock,
        *,
        concurrency: int = 4,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random: Callable[[], float] = random_module.random,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if concurrency < 1:
            msg = "concurrency must be at least 1"
            raise ValueError(msg)
        self.handlers = dict(handlers)
        self.store = store
        self.events = events
        self.clock = clock
        self.concurrency = concurrency
        self.retry = retry or RetryPolicy()
        self.sleep = sleep
        self.random = random
        self.monotonic = monotonic

    async def execute(self, run: Run) -> Run:
        """Run (or resume) every step it can and return the finished run.

        A PENDING run starts; a RUNNING run (saved by a worker that stopped) resumes, and its
        steps that were mid-attempt start again. Finished runs and runs waiting for approval
        are returned unchanged.
        """
        missing = {step.action for step in run.graph.steps} - set(self.handlers)
        if missing:
            raise UnknownActionError(missing)
        if run.is_terminal or run.status is RunStatus.WAITING_APPROVAL:
            return run
        resumed = run.status is RunStatus.RUNNING
        if not resumed:
            run = run.move_to(RunStatus.RUNNING)
        for step_id in run.ids_in(StepStatus.RUNNING):
            run = run.with_step(
                step_id, run.steps[step_id].model_copy(update={"status": StepStatus.PENDING})
            )
        return await _Execution(self, run).go(resumed=resumed)


class _Execution:
    """State of one call to ``DagScheduler.execute``."""

    def __init__(self, scheduler: DagScheduler, run: Run) -> None:
        self.s = scheduler
        self.run = run
        self.tracker = BudgetTracker(run.budget, run.usage, scheduler.monotonic)
        self.lock = asyncio.Lock()
        self.slots = asyncio.Semaphore(scheduler.concurrency)
        self.budget_stop: BudgetLimit | None = None
        self.unblocked_checked = False
        """True while no step has failed or been skipped since ``skip_blocked`` last looked."""
        self.in_flight: dict[str, asyncio.Task[None]] = {}
        """The task of every step started and not yet collected, by step id."""

    async def go(self, *, resumed: bool) -> Run:
        await self.save(self.run)
        await self.emit(RunStarted(run_id=self.run.id, at=self.s.clock.now(), resumed=resumed))
        in_flight = self.in_flight
        try:
            while True:
                await self.skip_blocked()
                # A cached result may have been written just before a crash.
                # run_step checks the cache before admitting any new work.
                for step_id in self.run.ready_steps():
                    if step_id not in in_flight:
                        in_flight[step_id] = asyncio.create_task(self.run_step(step_id))
                if not in_flight:
                    break
                done, _ = await asyncio.wait(
                    in_flight.values(), return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    if not task.cancelled():  # only cancel_unneeded cancels a step's task
                        task.result()  # an unexpected error (e.g. the store is down) stops it
                for step_id in [k for k, t in in_flight.items() if t.done()]:
                    del in_flight[step_id]
        except BaseException:
            for task in in_flight.values():
                task.cancel()
            await asyncio.gather(*in_flight.values(), return_exceptions=True)
            raise
        await self.skip_leftovers()
        return await self.finish()

    async def run_step(self, step_id: str) -> None:
        step = self.run.graph.step(step_id)
        key = self.run.idempotency_key(step_id)
        attempts = self.run.steps[step_id].attempts
        initial_attempts = attempts
        while True:
            async with self.slots:
                cached = await self.s.store.get_step_result(key)
                if cached is not None:
                    problem = self.bad_new_steps(cached)
                    if problem is not None:
                        await self.fail(step_id, attempts, problem)
                    else:
                        await self.succeed(step_id, attempts, cached, reused=True)
                    return
                limit = self.tracker.exhausted()
                if limit is not None and attempts == initial_attempts:
                    self.budget_stop = limit
                    await self.skip(step_id, f"{limit} budget exhausted")
                    return
                if limit is not None:
                    self.budget_stop = limit
                    await self.fail(step_id, attempts, f"{limit} budget exhausted before retry")
                    return
                if attempts == 0:
                    # Count a step once: not per attempt, and not again when a run resumes.
                    self.tracker.charge(Usage(steps=1))
                attempts += 1
                await self.set_state(
                    step_id, StepState(status=StepStatus.RUNNING, attempts=attempts)
                )
                await self.emit(
                    StepStarted(
                        run_id=self.run.id, at=self.s.clock.now(), step_id=step_id, attempt=attempts
                    )
                )
                try:
                    result = await self.attempt(step, attempts, key)
                except BudgetExceededError as exc:
                    self.budget_stop = exc.limit
                    await self.fail(step_id, attempts, str(exc))
                    return
                except NonRetryableStepError as exc:
                    await self.fail(step_id, attempts, _describe(exc))
                    return
                except Exception as exc:  # any other handler error is a failed attempt
                    error = _describe(exc)
                    if attempts >= step.max_attempts:
                        await self.fail(step_id, attempts, error)
                        return
                else:
                    problem = self.bad_new_steps(result)
                    if problem is not None:
                        await self.fail(step_id, attempts, problem)
                        return
                    await self.s.store.put_step_result(key, result)
                    await self.succeed(step_id, attempts, result, reused=False)
                    return
            delay = self.s.retry.delay(attempts, self.s.random)
            await self.emit(
                StepRetrying(
                    run_id=self.run.id,
                    at=self.s.clock.now(),
                    step_id=step_id,
                    attempt=attempts,
                    delay_s=delay,
                    error=error,
                )
            )
            await self.s.sleep(delay)

    async def attempt(self, step: Step, attempt: int, key: str) -> StepResult:
        deps = sorted(step.depends_on)
        evidence: dict[str, Evidence] = {}
        for dep in deps:
            for item in self.run.steps[dep].evidence:
                if item.id is not None:
                    evidence.setdefault(item.id, item)
        ctx = StepContext(
            run_id=self.run.id,
            incident_id=self.run.incident_id,
            step=step,
            attempt=attempt,
            idempotency_key=key,
            upstream={dep: self.run.steps[dep].output for dep in deps},
            budget=self.tracker,
            upstream_steps={dep: self.run.graph.step(dep) for dep in deps},
            upstream_findings={
                dep: self.run.steps[dep].findings
                for dep in deps
                if self.run.steps[dep].status is StepStatus.SUCCEEDED
            },
            upstream_evidence=evidence,
        )
        timeout = step.timeout_s
        wall_left = self.tracker.remaining_wall_s()
        if wall_left is not None:
            timeout = min(timeout, wall_left)
        attributes: dict[str, str | int] = {
            "incidentpilot.step": step.id,
            "incidentpilot.action": step.action,
            "incidentpilot.attempt": attempt,
        }
        with run_span(self.run.id, f"step {step.id}", attributes) as span:
            try:
                async with asyncio.timeout(timeout):
                    result = await self.s.handlers[step.action](ctx)
            except TimeoutError as exc:
                msg = f"timed out after {timeout:g}s"
                raise TimeoutError(msg) from exc
            span.set_attribute("incidentpilot.findings", len(result.findings))
            span.set_attribute("incidentpilot.new_steps", len(result.new_steps))
            return result

    def bad_new_steps(self, result: StepResult) -> str | None:
        """Why the steps a result adds cannot join the graph, or None when they can.

        A step that adds a clashing id, an unknown dependency or a cycle fails (it is not
        retried: the handler would add the same steps again).
        """
        if not result.new_steps:
            return None
        try:
            self.run.graph.extended(result.new_steps)
        except GraphError as exc:
            return "could not add steps: " + _describe(exc)
        return None

    async def succeed(
        self, step_id: str, attempts: int, result: StepResult, *, reused: bool
    ) -> None:
        state = StepState(
            status=StepStatus.SUCCEEDED,
            attempts=attempts,
            output=result.output,
            findings=result.findings,
            evidence=result.evidence,
            needs_approval=result.needs_approval,
        )
        added: tuple[str, ...] = ()
        async with self.lock:
            before = self.run.graph.ids
            self.run = self.run.extend(result.new_steps)
            added = tuple(s.id for s in result.new_steps if s.id not in before)
        await self.set_state(step_id, state)
        if added:
            await self.emit(
                StepsAdded(run_id=self.run.id, at=self.s.clock.now(), step_id=step_id, added=added)
            )
        await self.emit(
            StepFinished(
                run_id=self.run.id,
                at=self.s.clock.now(),
                step_id=step_id,
                attempts=attempts,
                reused=reused,
            )
        )
        if result.cancel:
            await self.cancel_unneeded(step_id, result.cancel)

    async def cancel_unneeded(self, by: str, step_ids: frozenset[str]) -> None:
        """Cancel the steps ``by`` made unnecessary that have not finished (ADR-0032).

        A running step's task is cancelled where it waits; what it already charged stays
        charged. Finished steps keep their result. Unknown ids are ignored.
        """
        for step_id in sorted(step_ids):
            state = self.run.steps.get(step_id)
            if state is None or state.status not in (StepStatus.PENDING, StepStatus.RUNNING):
                continue
            task = self.in_flight.get(step_id)
            if task is not None and not task.done():
                task.cancel()
            await self.mark_cancelled(step_id, f"not needed: {by} confirmed the root cause")

    async def mark_cancelled(self, step_id: str, reason: str) -> None:
        self.unblocked_checked = False
        attempts = self.run.steps[step_id].attempts
        await self.set_state(
            step_id, StepState(status=StepStatus.CANCELLED, attempts=attempts, error=reason)
        )
        await self.emit(
            StepSkipped(
                run_id=self.run.id,
                at=self.s.clock.now(),
                step_id=step_id,
                reason="cancelled, " + reason,
            )
        )

    async def fail(self, step_id: str, attempts: int, error: str) -> None:
        self.unblocked_checked = False
        await self.set_state(
            step_id, StepState(status=StepStatus.FAILED, attempts=attempts, error=error)
        )
        await self.emit(
            StepFailed(
                run_id=self.run.id,
                at=self.s.clock.now(),
                step_id=step_id,
                attempts=attempts,
                error=error,
            )
        )

    async def skip(self, step_id: str, reason: str) -> None:
        self.unblocked_checked = False
        attempts = self.run.steps[step_id].attempts
        await self.set_state(
            step_id, StepState(status=StepStatus.SKIPPED, attempts=attempts, error=reason)
        )
        await self.emit(
            StepSkipped(run_id=self.run.id, at=self.s.clock.now(), step_id=step_id, reason=reason)
        )

    async def skip_blocked(self) -> None:
        """Skip pending steps that can never start because a dependency failed or was skipped.

        Done as soon as it is known (not only at the end), so a ``join`` step waiting on them
        can then start. Only a failure or a skip can block a step, so the graph is walked only
        after one of those; a run where everything succeeds never walks it.
        """
        if self.unblocked_checked:
            return
        self.unblocked_checked = True
        for step_id in self.run.graph.topological_order():
            step = self.run.graph.step(step_id)
            if step.join or self.run.steps[step_id].status is not StepStatus.PENDING:
                continue
            statuses = {dep: self.run.steps[dep].status for dep in step.depends_on}
            blocked = sorted(dep for dep, status in statuses.items() if status in _NOT_DONE)
            if not blocked:
                continue
            if all(statuses[dep] is StepStatus.CANCELLED for dep in blocked):
                await self.mark_cancelled(
                    step_id, "not needed: " + ", ".join(blocked) + " cancelled"
                )
            else:
                await self.skip(step_id, "dependency did not succeed: " + ", ".join(blocked))

    async def skip_leftovers(self) -> None:
        """Skip every step that never ran: its dependency failed, or the budget ran out."""
        for step_id in self.run.graph.topological_order():
            if self.run.steps[step_id].status is not StepStatus.PENDING:
                continue
            step = self.run.graph.step(step_id)
            waiting_for = (
                {StepStatus.PENDING, StepStatus.RUNNING}
                if step.join
                else {StepStatus.PENDING, StepStatus.RUNNING, *_NOT_DONE}
            )
            blocked = sorted(
                dep for dep in step.depends_on if self.run.steps[dep].status in waiting_for
            )
            if blocked:
                await self.skip(step_id, "dependency did not succeed: " + ", ".join(blocked))
            else:
                self.budget_stop = self.budget_stop or self.tracker.exhausted()
                await self.skip(step_id, f"{self.budget_stop} budget exhausted")

    async def finish(self) -> Run:
        waiting = self.run.approval_step()
        if waiting is not None and self.run.outcome() is not RunStatus.FAILED:
            return await self.wait_for_approval(waiting)
        status = self.run.outcome()
        reason: str | None = None
        if status is not RunStatus.SUCCEEDED:
            reason = (
                f"{self.budget_stop} budget exhausted"
                if self.budget_stop is not None
                else self.summary()
            )
        async with self.lock:
            self.run = self.run.with_usage(self.tracker.usage()).move_to(status, reason)
            await self.s.store.save_run(self.run)
        await self.emit(
            RunFinished(
                run_id=self.run.id,
                at=self.s.clock.now(),
                status=status,
                reason=reason,
                usage=self.run.usage,
            )
        )
        return self.run

    async def wait_for_approval(self, step_id: str) -> Run:
        """Park the run: a step proposed a tested fix, and only a person may decide on it."""
        async with self.lock:
            self.run = self.run.with_usage(self.tracker.usage()).move_to(
                RunStatus.WAITING_APPROVAL, f"fix proposed by {step_id} waits for approval"
            )
            await self.s.store.save_run(self.run)
        await self.emit(
            ApprovalRequested(run_id=self.run.id, at=self.s.clock.now(), step_id=step_id)
        )
        return self.run

    def summary(self) -> str:
        parts = []
        for label, status in (("failed", StepStatus.FAILED), ("skipped", StepStatus.SKIPPED)):
            ids = sorted(self.run.ids_in(status))
            if ids:
                parts.append(f"{label}: {', '.join(ids)}")
        return "; ".join(parts)

    async def set_state(self, step_id: str, state: StepState) -> None:
        async with self.lock:
            self.run = self.run.with_step(step_id, state).with_usage(self.tracker.usage())
            await self.s.store.save_run(self.run)

    async def save(self, run: Run) -> None:
        async with self.lock:
            await self.s.store.save_run(run)

    async def emit(self, event: RunEvent) -> None:
        try:
            await self.s.events.publish(event)
        except Exception:
            logger.exception("event sink failed on %s; the run goes on", event.kind)


_NOT_DONE = frozenset({StepStatus.FAILED, StepStatus.SKIPPED, StepStatus.CANCELLED})
"""Finished without a result a dependent step could use."""


def _describe(exc: BaseException) -> str:
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
