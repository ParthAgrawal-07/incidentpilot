"""IncidentPilot's investigation rebuilt as a LangGraph graph (IP-23, ADR-0025).

The same planner, logs, metrics and code agents, critic, prompts, LLM client and tool port as
the product; only the orchestration changes. Instead of ``DagScheduler`` the run is driven by
a LangGraph ``StateGraph``:

    plan -> dispatch -> investigator (one per ready step, in parallel) --+
                     -> critic (when its inputs are done) -------------+-> collect -> dispatch
                     -> finish (nothing left to start, or the budget is used up)

``dispatch`` sends every step whose dependencies are done to its node with ``Send``, so all of
them run in one LangGraph superstep; ``collect`` folds their results into the run, adds any
steps the critic asked for (follow-ups and its recheck) and dispatches again. The state is the
domain ``Run``, so the report comes from the same ``build_report`` and is scored the same way.
A checkpointer saves the state after every superstep under the run's id.

This is a comparison, not a second product: it keeps no run store, queue or events, proposes
no fixes, and does not write resolved incidents to memory. See docs/langgraph-comparison.md.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, TypedDict
from uuid import UUID, uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send
from pydantic import BaseModel, ConfigDict

from incidentpilot.agents.planner import Planner
from incidentpilot.domain.budget import Budget, BudgetExceededError, Usage
from incidentpilot.domain.catalog import ServiceCatalog
from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.graph import Step
from incidentpilot.domain.models import Alert
from incidentpilot.domain.review import CRITIC_ACTION
from incidentpilot.domain.run import Run, RunStatus, StepState, StepStatus
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext, StepHandler

INVESTIGATOR = "investigator"
CRITIC = "critic"


class StepOutcome(BaseModel):
    """What one step node hands back: the step's new state, steps it adds and what it spent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    state: StepState
    new_steps: tuple[Step, ...] = ()
    spent: Usage = Usage()


def _wave(done: list[StepOutcome] | None, new: list[StepOutcome] | None) -> list[StepOutcome]:
    """Reducer for the outcomes of one superstep; ``None`` clears them once collected."""
    return [] if new is None else [*(done or []), *new]


class FlowState(TypedDict, total=False):
    alert: Alert
    run: Run
    started: float
    """Monotonic clock reading when the run started, for its wall time."""
    done: Annotated[list[StepOutcome] | None, _wave]


class StepTask(TypedDict):
    """What ``Send`` gives a step node: the run as it was when the step became ready."""

    run: Run
    step_id: str


@dataclass
class LangGraphFlow:
    """Builds and runs the graph. ``handlers`` are the product's agents, by action."""

    planner: Planner
    catalog: ServiceCatalog
    handlers: Mapping[str, StepHandler]
    budget: Budget = field(default_factory=Budget)
    checkpointer: BaseCheckpointSaver[Any] | None = None
    retry_delay_s: float = 1.0
    concurrency: int = 4
    """Most steps running at once, like the scheduler's ``worker_concurrency``."""
    monotonic: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] | None = None
    """When runs are created; the alert's start time when not given."""

    def build(self) -> CompiledStateGraph[FlowState, None, FlowState, FlowState]:
        graph = StateGraph(FlowState)
        graph.add_node("plan", self._plan)
        graph.add_node(INVESTIGATOR, self._step, input_schema=StepTask)  # type: ignore[arg-type]
        graph.add_node(CRITIC, self._step, input_schema=StepTask)  # type: ignore[arg-type]
        graph.add_node("collect", self._collect)
        graph.add_node("finish", self._finish)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges("plan", self._dispatch, [INVESTIGATOR, CRITIC, "finish"])
        graph.add_edge(INVESTIGATOR, "collect")
        graph.add_edge(CRITIC, "collect")
        graph.add_conditional_edges("collect", self._dispatch, [INVESTIGATOR, CRITIC, "finish"])
        graph.add_edge("finish", END)
        return graph.compile(checkpointer=self.checkpointer or InMemorySaver())

    async def investigate(self, alert: Alert, run_id: UUID | None = None) -> Run:
        """Plan and run an investigation of ``alert``; return the finished run."""
        thread = str(run_id or uuid4())
        config: RunnableConfig = {
            "configurable": {"thread_id": thread},
            "recursion_limit": 100,
            "max_concurrency": self.concurrency,
        }
        final = await self.build().ainvoke(FlowState(alert=alert), config)
        run: Run = final["run"]
        return run

    # ---- nodes ----------------------------------------------------------------------------

    async def _plan(self, state: FlowState) -> FlowState:
        alert = state["alert"]
        started = self.monotonic()
        plan = await self.planner.plan(alert, self.catalog, self.budget)
        created = self.now() if self.now is not None else alert.starts_at
        run = plan.start_run(created, self.budget).move_to(RunStatus.RUNNING)
        return {"run": run, "started": started}

    def _dispatch(self, state: FlowState) -> Sequence[Send] | str:
        run = state["run"]
        if run.budget.exhausted_by(self._usage(state, run)) is not None:
            return "finish"
        ready = run.ready_steps()
        if not ready:
            return "finish"
        return [
            Send(
                CRITIC if run.graph.step(s).action == CRITIC_ACTION else INVESTIGATOR,
                StepTask(run=run, step_id=s),
            )
            for s in ready
        ]

    async def _step(self, task: StepTask) -> FlowState:
        """Run one step with its agent, retrying a failed attempt up to the step's limit.

        LangGraph's own RetryPolicy is not used: when it runs out it fails the whole graph,
        and here a failed step must only degrade the report (the run ends PARTIAL).
        """
        run, step = task["run"], task["run"].graph.step(task["step_id"])
        tracker = BudgetTracker(run.budget, run.usage, self.monotonic)
        tracker.charge(Usage(steps=1))
        error = ""
        attempts = 0
        while attempts < step.max_attempts:
            attempts += 1
            try:
                async with asyncio.timeout(step.timeout_s):
                    result = await self.handlers[step.action](self._context(run, step, tracker))
            except (BudgetExceededError, NonRetryableStepError) as exc:
                error = str(exc) or type(exc).__name__
                break
            except Exception as exc:  # any other error is a failed attempt
                error = str(exc) or type(exc).__name__
                if attempts < step.max_attempts:
                    await asyncio.sleep(self.retry_delay_s * 2 ** (attempts - 1))
                continue
            state = StepState(
                status=StepStatus.SUCCEEDED,
                attempts=attempts,
                output=result.output,
                findings=result.findings,
                evidence=result.evidence,
                needs_approval=result.needs_approval,
            )
            outcome = StepOutcome(
                step_id=step.id, state=state, new_steps=result.new_steps, spent=_spent(tracker, run)
            )
            return {"done": [outcome]}
        failed = StepState(status=StepStatus.FAILED, attempts=attempts, error=error)
        return {"done": [StepOutcome(step_id=step.id, state=failed, spent=_spent(tracker, run))]}

    async def _collect(self, state: FlowState) -> FlowState:
        run = state["run"]
        spent = Usage()
        for outcome in state.get("done") or []:
            run = run.extend(outcome.new_steps).with_step(outcome.step_id, outcome.state)
            spent = spent + outcome.spent
        run = run.charge(spent)
        run = _skip_blocked(run.with_usage(self._usage(state, run)))
        return {"run": run, "done": None}

    async def _finish(self, state: FlowState) -> FlowState:
        run = state["run"]
        reason: str | None = None
        limit = run.budget.exhausted_by(self._usage(state, run))
        for step_id in run.ids_in(StepStatus.PENDING):
            why = f"{limit} budget exhausted" if limit else "dependency did not succeed"
            run = run.with_step(step_id, StepState(status=StepStatus.SKIPPED, error=why))
        status = run.outcome()
        if status is not RunStatus.SUCCEEDED:
            reason = f"{limit} budget exhausted" if limit else _summary(run)
        run = run.with_usage(self._usage(state, run)).move_to(status, reason)
        return {"run": run}

    # ---- helpers --------------------------------------------------------------------------

    def _usage(self, state: FlowState, run: Run) -> Usage:
        wall = self.monotonic() - state.get("started", self.monotonic())
        return run.usage.model_copy(update={"wall_s": wall})

    @staticmethod
    def _context(run: Run, step: Step, tracker: BudgetTracker) -> StepContext:
        deps = sorted(step.depends_on)
        evidence: dict[str, Evidence] = {}
        for dep in deps:
            for item in run.steps[dep].evidence:
                if item.id is not None:
                    evidence.setdefault(item.id, item)
        return StepContext(
            run_id=run.id,
            incident_id=run.incident_id,
            step=step,
            attempt=1,
            idempotency_key=run.idempotency_key(step.id),
            upstream={dep: run.steps[dep].output for dep in deps},
            budget=tracker,
            upstream_steps={dep: run.graph.step(dep) for dep in deps},
            upstream_findings={
                dep: run.steps[dep].findings
                for dep in deps
                if run.steps[dep].status is StepStatus.SUCCEEDED
            },
            upstream_evidence=evidence,
        )


def _spent(tracker: BudgetTracker, run: Run) -> Usage:
    """What the step added to the run's usage (wall time is the run's, not the step's)."""
    used = tracker.usage()
    return Usage(
        tokens=used.tokens - run.usage.tokens,
        cost_usd=used.cost_usd - run.usage.cost_usd,
        steps=used.steps - run.usage.steps,
    )


def _skip_blocked(run: Run) -> Run:
    """Skip pending steps whose dependency failed or was skipped (``join`` steps still wait)."""
    changed = True
    while changed:
        changed = False
        for step_id in run.graph.topological_order():
            step = run.graph.step(step_id)
            if step.join or run.steps[step_id].status is not StepStatus.PENDING:
                continue
            blocked = sorted(
                d
                for d in step.depends_on
                if run.steps[d].status in (StepStatus.FAILED, StepStatus.SKIPPED)
            )
            if blocked:
                why = "dependency did not succeed: " + ", ".join(blocked)
                run = run.with_step(step_id, StepState(status=StepStatus.SKIPPED, error=why))
                changed = True
    return run


def _summary(run: Run) -> str:
    parts = []
    for label, status in (("failed", StepStatus.FAILED), ("skipped", StepStatus.SKIPPED)):
        ids = sorted(run.ids_in(status))
        if ids:
            parts.append(f"{label}: {', '.join(ids)}")
    return "; ".join(parts)
