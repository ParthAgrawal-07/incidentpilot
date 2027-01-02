"""Investigation plans: what the planner proposes, and the checks that turn one into a graph.

A model proposes a ``PlanSpec``; ``build_graph`` accepts it only if every step has a valid id,
a known kind and a known service, the steps fit the step budget, and they form a DAG. When the
model cannot produce such a plan, ``default_plan`` gives a safe one built from the catalog.
Everything here is pure: no I/O, no clock, no randomness.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from incidentpilot.domain.catalog import ServiceCatalog
from incidentpilot.domain.graph import GraphError, Step, StepId, TaskGraph, check_steps
from incidentpilot.domain.models import Alert

_STEP_ID: TypeAdapter[str] = TypeAdapter(StepId)
PLAN_STEP_ID = "plan"
PLAN_ACTION = "planner"
PRIVATE = "private"
"""The planning step's input that marks a run only its owner may read (ADR-0071)."""
PLAN_WALL_S = 180.0
"""How long planning may take before the default plan is used instead."""

_SLUG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


class StepKind(StrEnum):
    """What a planned step investigates. Each kind is handled by one agent."""

    LOGS = "logs"
    METRICS = "metrics"
    CODE = "code"

    @property
    def action(self) -> str:
        """The step action (handler name) for this kind, e.g. ``metrics_agent``."""
        return f"{self.value}_agent"


class PlanError(ValueError):
    """A proposed plan cannot become a task graph. The message says why, for a retry prompt."""


class PlannedStep(BaseModel):
    """One step as the planner proposes it. Checked by ``build_graph``, not here."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="Lower-case slug, unique in the plan, e.g. metrics-payments.")
    kind: str = Field(description="One of: logs, metrics, code.")
    service: str = Field(description="Service to investigate.")
    question: str = Field(default="", description="What this step should find out.")
    depends_on: list[str] = Field(default_factory=list, description="Ids of earlier steps.")


class PlanSpec(BaseModel):
    """A proposed investigation plan."""

    model_config = ConfigDict(frozen=True)

    rationale: str = Field(default="", description="One or two sentences on why this plan.")
    steps: list[PlannedStep] = Field(default_factory=list)


def _check_max_steps(max_steps: int) -> None:
    if max_steps < 1:
        msg = f"max_steps must be at least 1, got {max_steps}"
        raise ValueError(msg)


def _kind(planned: PlannedStep) -> StepKind:
    value = planned.kind.strip().lower()
    for kind in StepKind:
        if kind.value == value:
            return kind
    known = ", ".join(k.value for k in StepKind)
    msg = f"step {planned.id!r} has unknown kind {planned.kind.strip()!r}; known kinds: {known}"
    raise PlanError(msg)


def _service(planned: PlannedStep, alert: Alert, catalog: ServiceCatalog) -> str:
    if planned.service == alert.service:
        return alert.service
    value = planned.service.strip().lower()
    if value in catalog or value == alert.service:
        return value
    known = ", ".join(sorted({*catalog.names, alert.service}))
    msg = (
        f"step {planned.id!r} investigates unknown service {planned.service.strip()!r}; "
        f"known services: {known}"
    )
    raise PlanError(msg)


def build_graph(spec: PlanSpec, alert: Alert, catalog: ServiceCatalog, max_steps: int) -> TaskGraph:
    """Turn a proposed plan into a TaskGraph, or raise PlanError saying what is wrong.

    Each step's inputs carry its service, its question and the alert, for the agent to use.
    """
    _check_max_steps(max_steps)
    if not spec.steps:
        msg = "the plan has no steps"
        raise PlanError(msg)
    if len(spec.steps) > max_steps:
        msg = f"the plan has {len(spec.steps)} steps; at most {max_steps} are allowed"
        raise PlanError(msg)
    alert_input: JsonValue = alert.model_dump(mode="json")
    steps: list[Step] = []
    for planned in spec.steps:
        try:
            _STEP_ID.validate_python(planned.id)
        except ValidationError:
            msg = (
                f"{planned.id!r} is not a valid step id; use lower-case letters, digits, "
                "'-' or '_', starting with a letter, at most 64 characters"
            )
            raise PlanError(msg) from None
        if planned.id == PLAN_STEP_ID:
            msg = f"the step id {PLAN_STEP_ID!r} is taken; choose another"
            raise PlanError(msg)
        kind = _kind(planned)
        service = _service(planned, alert, catalog)
        steps.append(
            Step(
                id=planned.id,
                action=kind.action,
                depends_on=frozenset(planned.depends_on),
                inputs={"service": service, "question": planned.question, "alert": alert_input},
            )
        )
    try:
        check_steps(steps)
    except GraphError as exc:
        raise PlanError(str(exc)) from exc
    return TaskGraph(steps=tuple(steps))


def planning_graph(alert: Alert, *, private: bool = False) -> TaskGraph:
    """The graph of a run that is not planned yet: one step, which plans it (ADR-0051).

    Its result adds the investigation's steps to the run. ``private`` marks a run that only its
    owner may read (ADR-0071). The mark is part of the run itself, so no lookup can lose it.
    """
    mark: dict[str, JsonValue] = {PRIVATE: True} if private else {}
    return TaskGraph.of(
        Step(
            id=PLAN_STEP_ID,
            action=PLAN_ACTION,
            inputs={"service": alert.service, "alert": alert.model_dump(mode="json"), **mark},
            timeout_s=PLAN_WALL_S + 30,
        )
    )


def _slug(name: str) -> str:
    """``Billing API`` -> ``billing-api``: lower-case letters and digits joined by dashes."""
    replaced = "".join(c if c in _SLUG_CHARS else "-" for c in name.lower())
    slug = "-".join(part for part in replaced.split("-") if part) or "service"
    return slug[:40]


def default_plan(alert: Alert, catalog: ServiceCatalog, max_steps: int) -> PlanSpec:
    """A safe plan when the model's plans are unusable, most useful steps first.

    Metrics and logs of the alerting service, then its code (after both, so the code agent can
    use what they found), then metrics and logs of each service it calls. Trimmed to
    ``max_steps``; every dependency is kept because steps only depend on earlier ones.
    """
    _check_max_steps(max_steps)
    service = alert.service
    own = _slug(service)
    metrics_id, logs_id = f"metrics-{own}", f"logs-{own}"
    steps = [
        PlannedStep(
            id=metrics_id,
            kind=StepKind.METRICS,
            service=service,
            question=f"Which metrics of {service} changed around the time of the alert?",
        ),
        PlannedStep(
            id=logs_id,
            kind=StepKind.LOGS,
            service=service,
            question=f"What errors or warnings did {service} log around the time of the alert?",
        ),
        PlannedStep(
            id=f"code-{own}",
            kind=StepKind.CODE,
            service=service,
            question=f"Which recent code or config change in {service} could explain it?",
            depends_on=[metrics_id, logs_id],
        ),
    ]
    for dep in catalog.dependencies(service):
        steps.append(
            PlannedStep(
                id=f"metrics-{dep}",
                kind=StepKind.METRICS,
                service=dep,
                question=f"Is {dep}, which {service} calls, showing errors or latency?",
            )
        )
        steps.append(
            PlannedStep(
                id=f"logs-{dep}",
                kind=StepKind.LOGS,
                service=dep,
                question=f"Did {dep}, which {service} calls, log errors around the alert?",
            )
        )
    return PlanSpec(
        rationale=(
            f"Default plan: check {service} and the services it calls, then its recent changes."
        ),
        steps=steps[:max_steps],
    )
