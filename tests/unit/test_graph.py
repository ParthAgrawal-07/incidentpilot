import pytest
from pydantic import ValidationError

from incidentpilot.domain.graph import (
    CycleError,
    DuplicateStepError,
    Step,
    TaskGraph,
    UnknownDependencyError,
)


def step(step_id: str, *deps: str) -> Step:
    return Step(id=step_id, action=f"{step_id}_agent", depends_on=frozenset(deps))


@pytest.fixture
def diamond() -> TaskGraph:
    """plan fans out to metrics and logs, which both feed report."""
    return TaskGraph.of(
        step("report", "metrics", "logs"),
        step("metrics", "plan"),
        step("logs", "plan"),
        step("plan"),
    )


def test_step_defaults() -> None:
    s = Step(id="metrics", action="metrics_agent")
    assert s.depends_on == frozenset()
    assert s.inputs == {}
    assert s.timeout_s == 60.0
    assert s.max_attempts == 3


@pytest.mark.parametrize("bad_id", ["", "Metrics", "1st", "has space", "a" * 65])
def test_step_id_must_be_a_short_lower_case_slug(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        Step(id=bad_id, action="x")


@pytest.mark.parametrize(
    "field", [{"timeout_s": 0}, {"max_attempts": 0}, {"action": ""}, {"surprise": 1}]
)
def test_step_rejects_bad_fields(field: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Step.model_validate({"id": "a", "action": "x", **field})


def test_step_is_immutable() -> None:
    with pytest.raises(ValidationError):
        step("a").action = "other"  # type: ignore[misc]


def test_topological_order_puts_dependencies_first_and_breaks_ties_by_id(
    diamond: TaskGraph,
) -> None:
    assert diamond.topological_order() == ("plan", "logs", "metrics", "report")


def test_order_does_not_depend_on_the_order_steps_were_given(diamond: TaskGraph) -> None:
    reversed_graph = TaskGraph.of(*reversed(diamond.steps))
    assert reversed_graph.topological_order() == diamond.topological_order()


def test_ready_starts_with_roots(diamond: TaskGraph) -> None:
    assert diamond.ready(completed=set()) == ("plan",)


def test_ready_releases_steps_whose_dependencies_completed(diamond: TaskGraph) -> None:
    assert diamond.ready(completed={"plan"}) == ("logs", "metrics")
    assert diamond.ready(completed={"plan", "logs"}) == ("metrics",)
    assert diamond.ready(completed={"plan", "logs", "metrics"}) == ("report",)
    assert diamond.ready(completed={"plan", "logs", "metrics", "report"}) == ()


def test_ready_leaves_out_started_steps(diamond: TaskGraph) -> None:
    assert diamond.ready(completed={"plan"}, started={"logs"}) == ("metrics",)


def test_dependents_and_descendants(diamond: TaskGraph) -> None:
    assert diamond.dependents("plan") == {"metrics", "logs"}
    assert diamond.descendants("plan") == {"metrics", "logs", "report"}
    assert diamond.descendants("report") == frozenset()
    with pytest.raises(KeyError, match="ghost"):
        diamond.dependents("ghost")


def test_step_lookup(diamond: TaskGraph) -> None:
    assert diamond.step("logs").action == "logs_agent"
    with pytest.raises(KeyError, match="nope"):
        diamond.step("nope")


def test_ids(diamond: TaskGraph) -> None:
    assert diamond.ids == {"plan", "metrics", "logs", "report"}


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(DuplicateStepError, match="'a' is used more than once") as err:
        TaskGraph.of(step("a"), step("a"))
    assert err.value.step_id == "a"


def test_unknown_dependency_is_rejected() -> None:
    with pytest.raises(UnknownDependencyError, match="'b' depends on unknown step 'ghost'") as e:
        TaskGraph.of(step("a"), step("b", "ghost"))
    assert (e.value.step_id, e.value.missing) == ("b", "ghost")


def test_cycle_is_rejected_and_named() -> None:
    with pytest.raises(CycleError, match="a -> c -> b -> a") as err:
        TaskGraph.of(step("a", "c"), step("b", "a"), step("c", "b"))
    assert err.value.cycle == ("a", "c", "b", "a")


def test_self_dependency_is_a_cycle() -> None:
    with pytest.raises(CycleError) as err:
        TaskGraph.of(step("a", "a"))
    assert err.value.cycle == ("a", "a")


def test_empty_graph_is_rejected() -> None:
    with pytest.raises(ValidationError):
        TaskGraph(steps=())


def test_deserialising_an_invalid_graph_fails_validation() -> None:
    raw = {"steps": [{"id": "a", "action": "x", "depends_on": ["a"]}]}
    with pytest.raises(ValidationError, match="dependency cycle"):
        TaskGraph.model_validate(raw)


def test_graph_round_trips_through_json(diamond: TaskGraph) -> None:
    assert TaskGraph.model_validate_json(diamond.model_dump_json()) == diamond


# ---- steps added while a run is going (IP-15) -------------------------------------------------


def test_extended_adds_steps_and_keeps_the_original(diamond: TaskGraph) -> None:
    more = Step(id="review", action="work", depends_on=frozenset({"report"}))
    bigger = diamond.extended([more])
    assert bigger.ids == diamond.ids | {"review"}
    assert "review" not in diamond.ids
    assert bigger.topological_order()[-1] == "review"


def test_extending_with_identical_steps_changes_nothing(diamond: TaskGraph) -> None:
    assert diamond.extended([diamond.step("plan")]) is diamond
    assert diamond.extended([]) is diamond


def test_extending_with_a_different_step_under_a_known_id_fails(diamond: TaskGraph) -> None:
    with pytest.raises(DuplicateStepError):
        diamond.extended([Step(id="plan", action="other")])


def test_extending_with_an_unknown_dependency_fails(diamond: TaskGraph) -> None:
    with pytest.raises(UnknownDependencyError):
        diamond.extended([Step(id="e", action="work", depends_on=frozenset({"zz"}))])


def test_a_join_step_waits_for_its_dependencies_to_finish_not_succeed() -> None:
    g = TaskGraph.of(
        Step(id="a", action="work"),
        Step(id="b", action="work"),
        Step(id="j", action="work", depends_on=frozenset({"a", "b"}), join=True),
        Step(id="n", action="work", depends_on=frozenset({"a", "b"})),
    )
    assert g.ready({"a"}, {"a", "b"}, finished={"a"}) == ()
    assert g.ready({"a"}, {"a", "b"}, finished={"a", "b"}) == ("j",)
    assert g.ready({"a", "b"}, {"a", "b"}) == ("j", "n")
