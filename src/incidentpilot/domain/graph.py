"""Steps and the task graph (DAG) a run executes.

A step names an action (for example the metrics agent) and the steps it waits for. The graph
refuses duplicate ids, unknown dependencies and cycles when it is built, so the scheduler only
ever sees a valid DAG. Everything here is pure: no I/O, no clock, no randomness.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping, Set
from functools import cached_property
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

StepId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
"""Lower-case id used in logs, idempotency keys and checkpoints, e.g. ``metrics``."""


class GraphError(ValueError):
    """The steps do not form a valid task graph."""


class DuplicateStepError(GraphError):
    """Two steps share an id."""

    def __init__(self, step_id: str) -> None:
        super().__init__(f"step id {step_id!r} is used more than once")
        self.step_id = step_id


class UnknownDependencyError(GraphError):
    """A step depends on a step id that is not in the graph."""

    def __init__(self, step_id: str, missing: str) -> None:
        super().__init__(f"step {step_id!r} depends on unknown step {missing!r}")
        self.step_id = step_id
        self.missing = missing


class CycleError(GraphError):
    """The dependencies loop back on themselves, so no order can satisfy them."""

    def __init__(self, cycle: tuple[str, ...]) -> None:
        super().__init__("dependency cycle: " + " -> ".join(cycle))
        self.cycle = cycle


class Step(BaseModel):
    """One unit of work in a run: which action to call and what it waits for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: StepId
    action: str = Field(min_length=1, description="Handler to run, e.g. metrics_agent.")
    depends_on: frozenset[StepId] = frozenset()
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    timeout_s: float = Field(default=60.0, gt=0, description="Limit for one attempt.")
    max_attempts: int = Field(default=3, ge=1, description="Attempts before the step fails.")
    join: bool = Field(
        default=False,
        description="Run once every dependency has finished, whether it succeeded or not "
        "(e.g. the critic, which reviews whatever the investigators found).",
    )


def check_steps(steps: Iterable[Step]) -> None:
    """Raise a GraphError if the steps are not a valid DAG; return None if they are."""
    by_id: dict[str, Step] = {}
    for step in steps:
        if step.id in by_id:
            raise DuplicateStepError(step.id)
        by_id[step.id] = step
    for step in sorted(by_id.values(), key=lambda s: s.id):
        for dep in sorted(step.depends_on):
            if dep not in by_id:
                raise UnknownDependencyError(step.id, dep)
    cycle = _find_cycle(by_id)
    if cycle is not None:
        raise CycleError(cycle)


def _find_cycle(by_id: dict[str, Step]) -> tuple[str, ...] | None:
    """Depth-first search in id order; return the first cycle found, closed on its start."""
    done: set[str] = set()
    path: list[str] = []
    on_path: set[str] = set()

    def visit(node: str) -> tuple[str, ...] | None:
        path.append(node)
        on_path.add(node)
        for dep in sorted(by_id[node].depends_on):
            if dep in on_path:
                start = path.index(dep)
                return (*path[start:], dep)
            if dep not in done:
                found = visit(dep)
                if found is not None:
                    return found
        on_path.discard(node)
        path.pop()
        done.add(node)  # only saves work: a finished node has no cycle below it
        return None

    for node in sorted(by_id):
        if node not in done:
            found = visit(node)
            if found is not None:
                return found
    return None


class TaskGraph(BaseModel):
    """A validated DAG of steps. Build one with ``TaskGraph.of(...)``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: tuple[Step, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _valid_dag(self) -> Self:
        check_steps(self.steps)
        return self

    @classmethod
    def of(cls, *steps: Step) -> TaskGraph:
        """Build a graph, raising the specific GraphError (not a ValidationError) if invalid."""
        check_steps(steps)
        return cls(steps=steps)

    # Derived indexes, computed once per graph (the graph is immutable). They keep the
    # scheduler's per-step cost flat as graphs grow to thousands of steps.

    @cached_property
    def ids(self) -> frozenset[str]:
        return frozenset(step.id for step in self.steps)

    @cached_property
    def _by_id(self) -> Mapping[str, Step]:
        return {step.id: step for step in self.steps}

    @cached_property
    def _dependents(self) -> Mapping[str, frozenset[str]]:
        found: dict[str, set[str]] = {step.id: set() for step in self.steps}
        for step in self.steps:
            for dep in step.depends_on:
                found[dep].add(step.id)
        return {step_id: frozenset(ids) for step_id, ids in found.items()}

    @cached_property
    def _order(self) -> tuple[str, ...]:
        waiting = {step.id: len(step.depends_on) for step in self.steps}
        heap = [step_id for step_id, count in waiting.items() if count == 0]
        heapq.heapify(heap)
        order: list[str] = []
        while heap:
            current = heapq.heappop(heap)
            order.append(current)
            for dependent in self._dependents[current]:
                waiting[dependent] -= 1
                if waiting[dependent] == 0:
                    heapq.heappush(heap, dependent)
        return tuple(order)

    def extended(self, steps: Iterable[Step]) -> TaskGraph:
        """A new graph with ``steps`` added (steps added while a run is going, e.g. by the critic).

        A step whose id is already in the graph is accepted only if it is identical, so adding
        the same steps twice (a resumed run replaying a stored result) changes nothing. Raises
        a GraphError if the result is not a valid DAG.
        """
        added: list[Step] = []
        for new in steps:
            existing = self._by_id.get(new.id)
            if existing is None:
                added.append(new)
            elif existing != new:
                raise DuplicateStepError(new.id)
        if not added:
            return self
        return TaskGraph.of(*self.steps, *added)

    def step(self, step_id: str) -> Step:
        """Return the step with this id, or raise KeyError."""
        return self._by_id[step_id]

    def topological_order(self) -> tuple[str, ...]:
        """Every step after all its dependencies; ties broken by id, so the order is stable."""
        return self._order

    def dependents(self, step_id: str) -> frozenset[str]:
        """Steps that list step_id directly in depends_on."""
        if step_id not in self._dependents:
            raise KeyError(step_id)
        return self._dependents[step_id]

    def descendants(self, step_id: str) -> frozenset[str]:
        """Every step that waits on step_id, directly or through other steps."""
        found: set[str] = set()
        frontier = [step_id]
        while frontier:
            for dependent in self.dependents(frontier.pop()):
                if dependent not in found:
                    found.add(dependent)
                    frontier.append(dependent)
        return frozenset(found)

    def ready(
        self,
        completed: Set[str],
        started: Set[str] = frozenset(),
        finished: Set[str] | None = None,
    ) -> tuple[str, ...]:
        """Steps not yet started whose dependencies allow them to start, in topological order.

        A normal step waits until its dependencies have ``completed`` (succeeded). A ``join``
        step waits until they have ``finished`` (succeeded, failed or skipped); ``finished``
        defaults to ``completed``.
        """
        done = completed if finished is None else finished
        return tuple(
            step_id
            for step_id in self.topological_order()
            if step_id not in completed
            and step_id not in started
            and self.step(step_id).depends_on <= (done if self.step(step_id).join else completed)
        )
