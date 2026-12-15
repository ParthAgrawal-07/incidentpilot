"""Property-based tests (Hypothesis) for task graphs, budgets and runs."""

import random
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.graph import CycleError, Step, TaskGraph
from incidentpilot.domain.run import Run, StepState, StepStatus

pytestmark = pytest.mark.property
NOW = datetime(2026, 12, 21, tzinfo=UTC)


@st.composite
def dags(draw: st.DrawFn, max_steps: int = 12) -> list[Step]:
    """Random DAGs: step i may only depend on steps before it, so no cycle is possible."""
    n = draw(st.integers(min_value=1, max_value=max_steps))
    ids = [f"s{i:02d}" for i in range(n)]
    steps = []
    for i, step_id in enumerate(ids):
        deps = draw(st.sets(st.sampled_from(ids[:i]), max_size=3)) if i else set()
        steps.append(Step(id=step_id, action="x", depends_on=frozenset(deps)))
    return draw(st.permutations(steps))


@given(steps=dags())
def test_topological_order_puts_every_dependency_first(steps: list[Step]) -> None:
    order = TaskGraph.of(*steps).topological_order()
    position = {step_id: i for i, step_id in enumerate(order)}
    assert len(order) == len(steps)
    for step in steps:
        assert all(position[dep] < position[step.id] for dep in step.depends_on)


@given(steps=dags(), seed=st.randoms(use_true_random=False))
def test_order_is_deterministic(steps: list[Step], seed: random.Random) -> None:
    shuffled = list(steps)
    seed.shuffle(shuffled)
    assert TaskGraph.of(*steps).topological_order() == TaskGraph.of(*shuffled).topological_order()


@given(steps=dags(), back=st.data())
def test_adding_a_back_edge_makes_a_cycle(steps: list[Step], back: st.DataObject) -> None:
    graph = TaskGraph.of(*steps)
    candidates = [(s.id, d) for s in steps for d in graph.descendants(s.id)]
    if not candidates:
        return
    ancestor, descendant = back.draw(st.sampled_from(sorted(candidates)))
    looped = [
        s.model_copy(update={"depends_on": s.depends_on | {descendant}}) if s.id == ancestor else s
        for s in steps
    ]
    with pytest.raises(CycleError):
        TaskGraph.of(*looped)


@given(steps=dags())
def test_succeeding_ready_steps_finishes_the_run(steps: list[Step]) -> None:
    run = Run.create(TaskGraph.of(*steps), created_at=NOW)
    for _ in steps:
        ready = run.ready_steps()
        assert ready
        run = run.with_step(ready[0], StepState(status=StepStatus.SUCCEEDED, attempts=1))
    assert run.ready_steps() == ()
    assert run.ids_in(StepStatus.SUCCEEDED) == run.graph.ids


usages = st.builds(
    Usage,
    tokens=st.integers(0, 10**6),
    cost_usd=st.decimals(0, 100, places=6),
    steps=st.integers(0, 100),
    wall_s=st.floats(0, 3600),
)


@given(a=usages, b=usages)
def test_usage_addition_is_commutative_and_never_shrinks(a: Usage, b: Usage) -> None:
    assert a + b == b + a
    total = a + b
    assert total.tokens >= a.tokens
    assert total.cost_usd >= a.cost_usd


@given(usage=usages, cap=st.integers(0, 10**6))
def test_exceeded_implies_exhausted(usage: Usage, cap: int) -> None:
    budget = Budget(max_tokens=cap, max_cost_usd=Decimal(cap) / 100)
    if budget.exceeded_by(usage) is not None:
        assert budget.exhausted_by(usage) is not None
