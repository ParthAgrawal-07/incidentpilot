"""A run split into rows and put back together is the same run (IP-36)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.adapters.postgres.run_rows import from_rows, to_rows
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.findings import CausalRole, Evidence, Finding, RootCauseCategory
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import Run, RunStatus, StepState, StepStatus
from tests.unit.test_graph_properties import NOW, dags

pytestmark = pytest.mark.property


@st.composite
def evidence(draw: st.DrawFn) -> Evidence:
    return Evidence(
        id=f"log:{draw(st.integers(0, 999))}",
        source=draw(st.sampled_from(["loki", "prometheus", "git"])),
        query="q",
        summary=draw(st.text(min_size=1, max_size=40)),
        observed_at=NOW + timedelta(seconds=draw(st.integers(-600, 600))),
    )


@st.composite
def states(draw: st.DrawFn, step_id: str) -> StepState:
    items = tuple(draw(st.lists(evidence(), max_size=4)))
    findings = tuple(
        Finding(
            step_id=step_id,
            claim=draw(st.text(min_size=1, max_size=30)),
            service=draw(st.none() | st.sampled_from(["orders", "payments"])),
            category=draw(st.none() | st.sampled_from(RootCauseCategory)),
            confidence=draw(st.floats(0, 1)),
            evidence=(draw(evidence()),),
            role=draw(st.none() | st.sampled_from(CausalRole)),
        )
        for _ in range(draw(st.integers(0, 2)))
    )
    return StepState(
        status=draw(st.sampled_from(StepStatus)),
        attempts=draw(st.integers(0, 3)),
        error=draw(st.none() | st.text(max_size=20)),
        output=draw(st.dictionaries(st.text(max_size=8), st.integers() | st.text(max_size=8))),
        findings=findings,
        evidence=items,
        needs_approval=draw(st.booleans()),
    )


@st.composite
def runs(draw: st.DrawFn) -> Run:
    steps: list[Step] = draw(dags(max_steps=6))
    graph = TaskGraph.of(
        *(
            s.model_copy(update={"inputs": {"service": "payments", "n": i}})
            for i, s in enumerate(steps)
        )
    )
    run = Run.create(
        graph,
        created_at=NOW,
        budget=Budget(max_tokens=draw(st.none() | st.integers(0, 10_000))),
        prompts=tuple(draw(st.lists(st.sampled_from(["planner/v3", "critic/v4"]), max_size=2))),
    )
    for step in graph.steps:
        run = run.with_step(step.id, draw(states(step.id)))
    return run.model_copy(
        update={
            "status": draw(st.sampled_from(RunStatus)),
            "reason": draw(st.none() | st.text(max_size=20)),
            "usage": Usage(tokens=draw(st.integers(0, 10_000))),
            "recovery_failures": draw(st.integers(0, 2)),
        }
    )


@given(runs())
def test_rows_put_back_together_give_the_same_run(run: Run) -> None:
    rows = to_rows(run)
    back = from_rows(rows.header, reversed(rows.steps))  # row order must not matter
    assert back == run
    assert list(back.steps) == [s.id for s in run.graph.steps]
    assert back.graph.steps == run.graph.steps


@given(runs(), st.data())
def test_changing_one_step_changes_only_that_step_s_digest(run: Run, data: st.DataObject) -> None:
    step_id = data.draw(st.sampled_from([s.id for s in run.graph.steps]))
    old = run.steps[step_id]
    changed = run.with_step(step_id, old.model_copy(update={"attempts": old.attempts + 1}))
    before, after = to_rows(run), to_rows(changed)
    differs = [
        a.step_id for a, b in zip(before.steps, after.steps, strict=True) if a.digest != b.digest
    ]
    assert differs == [step_id]
    assert before.header_digest == after.header_digest
