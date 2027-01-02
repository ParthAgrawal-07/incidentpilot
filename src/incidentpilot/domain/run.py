"""A run: one execution of a task graph for an incident, with its status, budget and results.

``Run`` is immutable; every change returns a new copy, so the scheduler can checkpoint any
version and a resumed worker sees exactly what was saved. The status machine is in
``_RUN_TRANSITIONS`` and drawn in docs/architecture/run-lifecycle.md (a test keeps them equal).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.fix import Approval
from incidentpilot.domain.graph import Step, StepId, TaskGraph


class RunStatus(StrEnum):
    """Where a run is in its life."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PARTIAL = "partial"


_RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset({RunStatus.RUNNING}),
    RunStatus.RUNNING: frozenset(
        {RunStatus.WAITING_APPROVAL, RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.PARTIAL}
    ),
    RunStatus.WAITING_APPROVAL: frozenset({RunStatus.SUCCEEDED, RunStatus.PARTIAL}),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.PARTIAL: frozenset(),
}

TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    status for status, targets in _RUN_TRANSITIONS.items() if not targets
)


class InvalidRunTransitionError(ValueError):
    """Raised when a run is moved to a status its current status cannot reach."""


class StepStatus(StrEnum):
    """Where one step of a run is."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    """Not needed: an earlier step already settled what it would have found (early exit)."""


class StepState(BaseModel):
    """Progress and result of one step within one run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: StepStatus = StepStatus.PENDING
    attempts: int = Field(default=0, ge=0)
    error: str | None = None
    output: dict[str, JsonValue] = Field(default_factory=dict)
    findings: tuple[Finding, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    """Every cited observation the step's tools returned: its part of the run's evidence store."""
    needs_approval: bool = False
    """The step proposed something (a tested fix) that a person must approve or reject."""


class StepResult(BaseModel):
    """What a successful step produced. Stored by idempotency key so a retry or a resumed
    worker reuses it instead of running the step again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    output: dict[str, JsonValue] = Field(default_factory=dict)
    findings: tuple[Finding, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    """Every cited observation the step's tools returned (``Evidence.id`` set)."""
    new_steps: tuple[Step, ...] = ()
    """Steps to add to the run's graph now, e.g. the critic's follow-up investigations."""
    needs_approval: bool = False
    """The run should wait for a person's decision once its steps are done (a tested fix)."""
    cancel: frozenset[StepId] = frozenset()
    """Steps this result makes unnecessary; the scheduler cancels any not yet finished
    (the early critic's exit, ADR-0032)."""


class Run(BaseModel):
    """One execution of a task graph, usually for one incident."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    incident_id: UUID | None = None
    graph: TaskGraph
    budget: Budget = Budget()
    recovery_failures: int = Field(default=0, ge=0)
    status: RunStatus = RunStatus.PENDING
    reason: str | None = Field(default=None, description="Why it ended FAILED or PARTIAL.")
    usage: Usage = Usage()
    steps: dict[str, StepState]
    created_at: datetime
    prompts: tuple[str, ...] = ()
    """Prompt versions the run used, e.g. ``planner/v1``, so results can be compared."""
    approval: Approval | None = None
    """A person's decision on the run's proposed fix, once made."""

    @model_validator(mode="after")
    def _one_state_per_step(self) -> Self:
        if set(self.steps) != self.graph.ids:
            msg = "steps must hold exactly one state per graph step"
            raise ValueError(msg)
        return self

    @classmethod
    def create(
        cls,
        graph: TaskGraph,
        created_at: datetime,
        budget: Budget | None = None,
        incident_id: UUID | None = None,
        prompts: tuple[str, ...] = (),
        run_id: UUID | None = None,
    ) -> Run:
        """A new PENDING run with every step PENDING and nothing spent.

        Pass ``run_id`` when the id must be known before the run exists (e.g. to reserve an
        idempotency key while the run is still being planned).
        """
        return cls(
            id=run_id or uuid4(),
            graph=graph,
            budget=budget or Budget(),
            incident_id=incident_id,
            steps={step_id: StepState() for step_id in graph.topological_order()},
            created_at=created_at,
            prompts=prompts,
        )

    @property
    def _order(self) -> tuple[str, ...]:
        return self.graph.topological_order()

    @property
    def trace_id(self) -> str:
        """The run's OpenTelemetry trace id (32 hex digits): its UUID, so every process that
        works on the run puts its spans in one trace without passing anything along (ADR-0023)."""
        return self.id.hex

    @property
    def private(self) -> bool:
        """Only the account that started it may read it (ADR-0071). Any mark but a plain False
        counts, so a damaged one hides the run instead of showing it."""
        marks = (step.inputs.get("private", False) for step in self.graph.steps)
        return any(mark is not False for mark in marks)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def can_move_to(self, target: RunStatus) -> bool:
        """Return True when the run lifecycle allows moving from the current status to target."""
        return target in _RUN_TRANSITIONS[self.status]

    def move_to(self, target: RunStatus, reason: str | None = None) -> Run:
        """Return a copy in the target status, or raise InvalidRunTransitionError."""
        if not self.can_move_to(target):
            msg = f"cannot move run {self.id} from {self.status} to {target}"
            raise InvalidRunTransitionError(msg)
        return self.model_copy(update={"status": target, "reason": reason})

    def idempotency_key(self, step_id: str) -> str:
        """Key that stays the same across retries and restarts of this step in this run."""
        self.graph.step(step_id)  # KeyError for an unknown step
        return f"{self.id}:{step_id}"

    def with_step(self, step_id: str, state: StepState) -> Run:
        """Return a copy with this step's state replaced."""
        if step_id not in self.steps:
            raise KeyError(step_id)
        return self.model_copy(update={"steps": {**self.steps, step_id: state}})

    def charge(self, spent: Usage) -> Run:
        """Return a copy with spent added to usage. Checking the budget is the caller's job."""
        return self.model_copy(update={"usage": self.usage + spent})

    def with_usage(self, usage: Usage) -> Run:
        """Return a copy whose usage is replaced, e.g. by a tracker's running total."""
        return self.model_copy(update={"usage": usage})

    def ids_in(self, *statuses: StepStatus) -> frozenset[str]:
        """Ids of the steps currently in any of the given statuses."""
        return frozenset(step_id for step_id, s in self.steps.items() if s.status in statuses)

    def ready_steps(self) -> tuple[str, ...]:
        """Pending steps that may start, in topological order: their dependencies have all
        succeeded, or (for a ``join`` step) have all finished one way or another."""
        succeeded = self.ids_in(StepStatus.SUCCEEDED)
        finished = self.ids_in(
            StepStatus.SUCCEEDED, StepStatus.FAILED, StepStatus.SKIPPED, StepStatus.CANCELLED
        )
        started = self.graph.ids - self.ids_in(StepStatus.PENDING)
        return self.graph.ready(completed=succeeded, started=started, finished=finished)

    def extend(self, steps: tuple[Step, ...]) -> Run:
        """Return a copy with ``steps`` added to the graph, each PENDING.

        Adding steps that are already there (identical) changes nothing, so a resumed worker
        can replay a stored result safely. Raises a GraphError for an invalid graph.
        """
        graph = self.graph.extended(steps)
        if graph is self.graph:
            return self
        new_states = {s.id: StepState() for s in steps if s.id not in self.steps}
        return self.model_copy(update={"graph": graph, "steps": {**self.steps, **new_states}})

    def evidence_store(self) -> dict[str, Evidence]:
        """The run's evidence store: every cited observation any step's tools returned, by id.

        The first step (in topological order) to return an id wins, so the store is stable.
        """
        store: dict[str, Evidence] = {}
        for step_id in self._order:
            for item in self.steps[step_id].evidence:
                if item.id is not None:
                    store.setdefault(item.id, item)
        return store

    def findings(self) -> tuple[Finding, ...]:
        """All findings of all steps, in topological step order."""
        return tuple(f for step_id in self._order for f in self.steps[step_id].findings)

    def approval_step(self) -> str | None:
        """The succeeded step whose proposal waits for a person, if any (the last one)."""
        waiting = [
            step_id
            for step_id in self._order
            if self.steps[step_id].status is StepStatus.SUCCEEDED
            and self.steps[step_id].needs_approval
        ]
        return waiting[-1] if waiting else None

    def decide(self, approval: Approval) -> Run:
        """Record a person's decision on the waiting fix and end the run.

        The run ends as its steps call for (``outcome``); a rejected fix does not undo the
        diagnosis. Raises InvalidRunTransitionError unless the run is waiting for approval.
        """
        if self.status is not RunStatus.WAITING_APPROVAL:
            msg = f"run {self.id} is {self.status}, not waiting for approval"
            raise InvalidRunTransitionError(msg)
        if approval.step_id != self.approval_step():
            msg = f"run {self.id} is not waiting for a decision on step {approval.step_id!r}"
            raise InvalidRunTransitionError(msg)
        status = self.outcome()
        reason = self.reason if status is not RunStatus.SUCCEEDED else None
        return self.move_to(status, reason).model_copy(update={"approval": approval})

    def outcome(self) -> RunStatus:
        """The terminal status the step results call for.

        SUCCEEDED when every step succeeded or was cancelled as unnecessary, FAILED when none
        succeeded, PARTIAL otherwise: a failed or skipped agent degrades the report rather than
        blocking it (NFR-10).
        """
        succeeded = self.ids_in(StepStatus.SUCCEEDED)
        cancelled = self.ids_in(StepStatus.CANCELLED)
        if succeeded | cancelled == self.graph.ids and (succeeded or not cancelled):
            return RunStatus.SUCCEEDED
        if not succeeded:
            return RunStatus.FAILED
        return RunStatus.PARTIAL
