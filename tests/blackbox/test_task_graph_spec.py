"""Black-box: task graph validation and ordering, from the IP-6 acceptance criteria.

"DAG validation rejects cycles and unknown dependencies; topological ordering is tested."
Techniques: equivalence partitioning of graph shapes (valid DAG, unknown dependency, cycle
of length 1, 2 and 3, cycle reachable only from a valid part) and an oracle for ordering
(every step after its dependencies; same input in any order gives the same order).
"""

import pytest

from incidentpilot.domain.graph import (
    CycleError,
    GraphError,
    Step,
    TaskGraph,
    UnknownDependencyError,
)


def s(step_id: str, *deps: str) -> Step:
    return Step(id=step_id, action="x", depends_on=frozenset(deps))


VALID_SHAPES = {
    "single step": [s("a")],
    "chain": [s("a"), s("b", "a"), s("c", "b")],
    "fan out": [s("a"), s("b", "a"), s("c", "a"), s("d", "a")],
    "fan in": [s("a"), s("b"), s("c"), s("d", "a", "b", "c")],
    "diamond": [s("a"), s("b", "a"), s("c", "a"), s("d", "b", "c")],
    "two islands": [s("a"), s("b", "a"), s("x"), s("y", "x")],
    "skip level": [s("a"), s("b", "a"), s("c", "a", "b")],
}

CYCLIC_SHAPES = {
    "self loop": [s("a", "a")],
    "two step loop": [s("a", "b"), s("b", "a")],
    "three step loop": [s("a", "c"), s("b", "a"), s("c", "b")],
    "loop behind a valid root": [s("root"), s("a", "root", "c"), s("b", "a"), s("c", "b")],
}


@pytest.mark.parametrize("steps", VALID_SHAPES.values(), ids=VALID_SHAPES.keys())
def test_valid_dag_is_accepted_and_ordered(steps: list[Step]) -> None:
    order = TaskGraph.of(*steps).topological_order()
    assert sorted(order) == sorted(step.id for step in steps)
    position = {step_id: i for i, step_id in enumerate(order)}
    for step in steps:
        assert all(position[dep] < position[step.id] for dep in step.depends_on)


@pytest.mark.parametrize("steps", VALID_SHAPES.values(), ids=VALID_SHAPES.keys())
def test_order_is_the_same_whatever_order_steps_are_given(steps: list[Step]) -> None:
    assert (
        TaskGraph.of(*steps).topological_order()
        == TaskGraph.of(*reversed(steps)).topological_order()
    )


@pytest.mark.parametrize("steps", CYCLIC_SHAPES.values(), ids=CYCLIC_SHAPES.keys())
def test_cycle_is_rejected(steps: list[Step]) -> None:
    with pytest.raises(CycleError) as err:
        TaskGraph.of(*steps)
    cycle = err.value.cycle
    assert cycle[0] == cycle[-1]
    assert len(cycle) >= 2


def test_unknown_dependency_is_rejected() -> None:
    with pytest.raises(UnknownDependencyError):
        TaskGraph.of(s("a"), s("b", "a", "missing"))


def test_every_graph_error_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="unknown step"):
        TaskGraph.of(s("a", "nope"))
    assert issubclass(CycleError, GraphError)
    assert issubclass(UnknownDependencyError, GraphError)


def test_running_steps_as_they_become_ready_visits_every_step_once() -> None:
    graph = TaskGraph.of(*VALID_SHAPES["diamond"])
    completed: set[str] = set()
    visited: list[str] = []
    while ready := graph.ready(completed):
        visited.append(ready[0])
        completed.add(ready[0])
    assert visited == list(graph.topological_order())
