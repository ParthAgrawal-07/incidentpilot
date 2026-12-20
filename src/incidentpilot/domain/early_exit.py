"""Early exit (IP-25, ADR-0032): review the alerting service first, skip the rest if settled.

With the ``parallel_early_exit`` optimization the plan's graph gets one more critic step, the
*early critic*. It waits only for the steps on the alerting service (and anything they depend
on) and reviews what they found. The other services' steps and the final critic wait for it.
When it confirms a root cause at or above a confidence threshold, its result cancels them, so
their model calls are never made. Otherwise they run and the final critic reviews everything,
as in v1. The waiting steps become join steps, so a failed early review only delays them.
Everything here is pure: no I/O, no clock, no randomness.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from incidentpilot.domain.graph import Step, StepId, TaskGraph
from incidentpilot.domain.review import CARRIED_INPUTS, CRITIC_ACTION

EARLY_EXIT_INPUT = "early_exit"
"""The early critic's input: its threshold and the steps an exit cancels."""

EARLY_CRITIC_ID = "critic-early"


class EarlyExit(BaseModel):
    """What the early critic may do: cancel ``cancel`` once a cause reaches ``threshold``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    threshold: float = Field(gt=0, le=1)
    cancel: tuple[StepId, ...] = Field(min_length=1)


def early_exit_of(step: Step) -> EarlyExit | None:
    """The early-exit plan a critic step carries, or None for an ordinary critic step."""
    raw = step.inputs.get(EARLY_EXIT_INPUT)
    if raw is None:
        return None
    try:
        return EarlyExit.model_validate(raw)
    except ValidationError:
        return None


def confirms(confidence: float, verified: bool, plan: EarlyExit) -> bool:
    """Whether a review is settled enough to stop: a named cause at or above the bar."""
    return verified and confidence >= plan.threshold


def _with_ancestors(graph: TaskGraph, ids: set[str]) -> set[str]:
    found = set(ids)
    todo = list(ids)
    while todo:
        for dep in graph.step(todo.pop()).depends_on:
            if dep not in found:
                found.add(dep)
                todo.append(dep)
    return found


def _free_id(graph: TaskGraph) -> str:
    step_id, n = EARLY_CRITIC_ID, 1
    while step_id in graph.ids:
        n += 1
        step_id = f"{EARLY_CRITIC_ID}-{n}"
    return step_id


def with_early_review(graph: TaskGraph, service: str, threshold: float) -> TaskGraph:
    """``graph`` plus an early critic over the alerting service's steps.

    Unchanged when the graph has no single critic step, or when the alerting service's steps
    are all of it or none of it (nothing would be skipped, so an early review only costs).
    """
    critics = [s for s in graph.steps if s.action == CRITIC_ACTION]
    if len(critics) != 1:
        return graph
    final = critics[0]
    investigators = {s.id for s in graph.steps if s.action != CRITIC_ACTION}
    wanted = service.strip().lower()
    first = {
        s.id
        for s in graph.steps
        if s.id in investigators and str(s.inputs.get("service", "")).strip().lower() == wanted
    }
    first = _with_ancestors(graph, first) & investigators
    later = investigators - first
    if not first or not later:
        return graph
    plan = EarlyExit(threshold=threshold, cancel=tuple(sorted(later | {final.id})))
    inputs: dict[str, JsonValue] = {
        "round": 1,
        EARLY_EXIT_INPUT: plan.model_dump(mode="json"),
    }
    for carried in CARRIED_INPUTS:
        if carried in final.inputs:
            inputs[carried] = final.inputs[carried]
    early = Step(
        id=_free_id(graph),
        action=CRITIC_ACTION,
        depends_on=frozenset(first),
        inputs=inputs,
        join=True,
        timeout_s=final.timeout_s,
    )
    return TaskGraph.of(*(_after(s, early.id, later | {final.id}) for s in graph.steps), early)


def _after(step: Step, early_id: str, gated: set[str]) -> Step:
    """``step``, made to wait for the early critic when it is one of the ``gated`` steps.

    A gated step becomes a join step: it starts once the early critic has finished, whatever
    the outcome, so a failed early review never blocks the rest of the run (it only delays it).
    """
    if step.id not in gated:
        return step
    return step.model_copy(update={"depends_on": step.depends_on | {early_id}, "join": True})
