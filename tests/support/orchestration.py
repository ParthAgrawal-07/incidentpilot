"""Helpers for scheduler tests: scripted handlers, a manual clock and a ready-made scheduler."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from incidentpilot.adapters.memory import InMemoryEventSink, InMemoryStateStore
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import Run, StepResult
from incidentpilot.orchestrator import DagScheduler, RetryPolicy, StepContext, StepHandler

NOW = datetime(2026, 12, 21, tzinfo=UTC)


class FixedClock:
    def now(self) -> datetime:
        return NOW


class ManualMonotonic:
    """A monotonic clock that only moves when a test says so."""

    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def step(step_id: str, *deps: str, action: str = "work", **kw: object) -> Step:
    return Step.model_validate({"id": step_id, "action": action, "depends_on": deps, **kw})


def graph(*steps: Step) -> TaskGraph:
    return TaskGraph.of(*steps)


def new_run(*steps: Step, budget: Budget | None = None) -> Run:
    return Run.create(graph(*steps), created_at=NOW, budget=budget)


@dataclass
class Recorder:
    """A handler that records calls and the peak number running at once.

    ``script`` maps a step id to what each attempt does: an exception to raise, a number of
    seconds to sleep, or None to succeed at once. Attempts past the script succeed.
    """

    script: Mapping[str, Sequence[BaseException | float | None]] = field(default_factory=dict)
    charge: Mapping[str, Usage] = field(default_factory=dict)
    calls: list[tuple[str, int]] = field(default_factory=list)
    contexts: list[StepContext] = field(default_factory=list)
    running: int = 0
    peak: int = 0

    async def __call__(self, ctx: StepContext) -> StepResult:
        self.calls.append((ctx.step.id, ctx.attempt))
        self.contexts.append(ctx)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            plan = self.script.get(ctx.step.id, [])
            action = plan[ctx.attempt - 1] if ctx.attempt <= len(plan) else None
            await asyncio.sleep(0)
            if isinstance(action, BaseException):
                raise action
            if isinstance(action, float | int):
                await asyncio.sleep(action)
            if ctx.step.id in self.charge:
                ctx.budget.charge(self.charge[ctx.step.id])
            return StepResult(output={"step": ctx.step.id, "attempt": ctx.attempt})
        finally:
            self.running -= 1

    def attempts_of(self, step_id: str) -> int:
        return sum(1 for s, _ in self.calls if s == step_id)


@dataclass
class Harness:
    scheduler: DagScheduler
    store: InMemoryStateStore
    sink: InMemoryEventSink
    handler: Recorder
    sleeps: list[float]
    monotonic: ManualMonotonic


def harness(
    handler: Recorder | None = None,
    *,
    concurrency: int = 4,
    handlers: Mapping[str, StepHandler] | None = None,
    random: Callable[[], float] = lambda: 0.5,
    store: InMemoryStateStore | None = None,
) -> Harness:
    recorder = handler or Recorder()
    sleeps: list[float] = []

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monotonic = ManualMonotonic()
    store = store or InMemoryStateStore()
    sink = InMemoryEventSink()
    scheduler = DagScheduler(
        handlers=handlers or {"work": recorder},
        store=store,
        events=sink,
        clock=FixedClock(),
        concurrency=concurrency,
        retry=RetryPolicy(base_delay_s=1.0, multiplier=2.0, max_delay_s=8.0),
        sleep=no_sleep,
        random=random,
        monotonic=monotonic,
    )
    return Harness(scheduler, store, sink, recorder, sleeps, monotonic)


def layered(width: int, depth: int) -> list[Step]:
    """depth layers of width steps; every step depends on every step of the layer before."""
    layers: list[list[str]] = [[f"l{d:03d}-{w:03d}" for w in range(width)] for d in range(depth)]
    steps: list[Step] = []
    for d, names in enumerate(layers):
        deps: Iterable[str] = layers[d - 1] if d else ()
        steps.extend(step(name, *deps) for name in names)
    return steps


def cost(usd: str) -> Usage:
    return Usage(cost_usd=Decimal(usd))
