"""White-box: paths through the graph code that the specification does not single out.

Covers the depth-first cycle search (a node finished on an earlier root is not searched
again, a cycle found below the first level is passed up, the reported cycle starts where the
loop closes) and the step-to-step bookkeeping of topological ordering and descendants.
"""

import pytest

from incidentpilot.domain import graph as graph_module
from incidentpilot.domain.graph import CycleError, Step, TaskGraph, check_steps


def s(step_id: str, *deps: str) -> Step:
    return Step(id=step_id, action="x", depends_on=frozenset(deps))


def by_id(*steps: Step) -> dict[str, Step]:
    return {step.id: step for step in steps}


def test_no_cycle_in_a_diamond_even_though_a_node_is_reached_twice() -> None:
    assert (
        graph_module._find_cycle(by_id(s("a"), s("b", "a"), s("c", "a"), s("d", "b", "c"))) is None
    )


def test_cycle_found_deep_in_the_search_is_returned_from_the_top() -> None:
    steps = by_id(s("a", "b"), s("b", "c"), s("c", "d"), s("d", "c"))
    assert graph_module._find_cycle(steps) == ("c", "d", "c")


def test_cycle_starts_at_the_node_that_closes_it_not_at_the_root() -> None:
    steps = by_id(s("a", "b"), s("b", "c"), s("c", "b"))
    assert graph_module._find_cycle(steps) == ("b", "c", "b")


def test_search_reaches_a_cycle_only_from_a_later_root() -> None:
    steps = by_id(s("a"), s("z", "y"), s("y", "z"))
    assert graph_module._find_cycle(steps) == ("y", "z", "y")


def test_path_is_unwound_after_a_finished_branch() -> None:
    # After finishing a -> b, the search from c must not think b is still on its path.
    assert graph_module._find_cycle(by_id(s("b"), s("a", "b"), s("c", "a", "b"))) is None


def test_check_steps_reports_unknown_dependency_before_cycle() -> None:
    with pytest.raises(graph_module.UnknownDependencyError):
        check_steps([s("a", "a", "ghost")])


def test_check_steps_accepts_a_generator() -> None:
    check_steps(s(name) for name in ("a", "b"))


def test_cycle_error_message_lists_the_loop() -> None:
    assert str(CycleError(("a", "b", "a"))) == "dependency cycle: a -> b -> a"


def test_dependent_counter_releases_a_step_only_after_its_last_dependency() -> None:
    graph = TaskGraph.of(s("a"), s("b"), s("c", "a", "b"), s("d"))
    assert graph.topological_order() == ("a", "b", "c", "d")


def test_descendants_does_not_loop_when_paths_merge() -> None:
    graph = TaskGraph.of(s("a"), s("b", "a"), s("c", "a"), s("d", "b", "c"), s("e", "d"))
    assert graph.descendants("a") == {"b", "c", "d", "e"}
    assert graph.descendants("b") == {"d", "e"}


def test_ready_needs_every_dependency_not_just_one() -> None:
    graph = TaskGraph.of(s("a"), s("b"), s("c", "a", "b"))
    assert graph.ready(completed={"a"}) == ("b",)
