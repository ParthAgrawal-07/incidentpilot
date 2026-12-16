"""Plans: what the planner proposes, checked by the domain before it becomes a TaskGraph."""

from datetime import UTC, datetime

import pytest

from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import (
    PlanError,
    PlannedStep,
    PlanSpec,
    StepKind,
    build_graph,
    default_plan,
)

ALERT = Alert(
    name="HighErrorRate",
    service="orders",
    severity=Severity.CRITICAL,
    summary="5xx above 5%",
    labels={"route": "/orders"},
    starts_at=datetime(2026, 12, 15, 20, 0, tzinfo=UTC),
)
CATALOG = ServiceCatalog.of(
    ServiceInfo(name="gateway", depends_on=("orders",)),
    ServiceInfo(name="orders", depends_on=("payments", "inventory")),
    ServiceInfo(name="payments"),
    ServiceInfo(name="inventory"),
)


def planned(
    step_id: str, kind: str = "metrics", service: str = "orders", *deps: str
) -> PlannedStep:
    return PlannedStep(id=step_id, kind=kind, service=service, depends_on=list(deps))


def spec(*steps: PlannedStep) -> PlanSpec:
    return PlanSpec(rationale="test", steps=list(steps))


def test_step_kinds_name_their_agent_actions() -> None:
    assert [k.value for k in StepKind] == ["logs", "metrics", "code"]
    assert StepKind.LOGS.action == "logs_agent"
    assert StepKind.METRICS.action == "metrics_agent"
    assert StepKind.CODE.action == "code_agent"


def test_a_valid_plan_becomes_a_task_graph() -> None:
    graph = build_graph(
        spec(
            planned("metrics", "metrics"),
            planned("logs", "logs"),
            PlannedStep(
                id="code",
                kind="code",
                service="orders",
                question="What changed?",
                depends_on=["metrics", "logs"],
            ),
        ),
        ALERT,
        CATALOG,
        max_steps=3,
    )
    assert graph.topological_order() == ("logs", "metrics", "code")
    code = graph.step("code")
    assert code.action == "code_agent"
    assert code.depends_on == {"metrics", "logs"}
    assert code.inputs["service"] == "orders"
    assert code.inputs["question"] == "What changed?"
    assert code.inputs["alert"] == {
        "name": "HighErrorRate",
        "service": "orders",
        "severity": "critical",
        "summary": "5xx above 5%",
        "labels": {"route": "/orders"},
        "starts_at": "2026-12-15T20:00:00Z",
    }
    assert graph.step("metrics").action == "metrics_agent"


def test_planned_step_defaults() -> None:
    step = PlannedStep(id="m", kind="metrics", service="orders")
    assert step.question == ""
    assert step.depends_on == []
    assert PlanSpec(steps=[step]).rationale == ""


def test_kinds_and_services_ignore_case_and_spaces() -> None:
    graph = build_graph(spec(planned("m", " Metrics ", " Payments")), ALERT, CATALOG, 1)
    assert graph.step("m").action == "metrics_agent"
    assert graph.step("m").inputs["service"] == "payments"


def test_the_alerting_service_is_allowed_even_if_not_catalogued() -> None:
    alert = ALERT.model_copy(update={"service": "billing"})
    graph = build_graph(spec(planned("m", "metrics", "billing")), alert, CATALOG, 1)
    assert graph.step("m").inputs["service"] == "billing"


def test_an_empty_plan_is_invalid() -> None:
    with pytest.raises(PlanError, match=r"^the plan has no steps$"):
        build_graph(spec(), ALERT, CATALOG, 5)


def test_a_plan_over_the_step_budget_is_invalid() -> None:
    steps = [planned(f"s{i}") for i in range(4)]
    with pytest.raises(PlanError, match=r"^the plan has 4 steps; at most 3 are allowed$"):
        build_graph(spec(*steps), ALERT, CATALOG, 3)
    assert len(build_graph(spec(*steps), ALERT, CATALOG, 4).steps) == 4


def test_unknown_step_kinds_are_invalid() -> None:
    with pytest.raises(
        PlanError, match=r"^step 't' has unknown kind 'traces'; known kinds: logs, metrics, code$"
    ):
        build_graph(spec(planned("m"), planned("t", "traces")), ALERT, CATALOG, 5)


def test_unknown_services_are_invalid() -> None:
    with pytest.raises(
        PlanError,
        match=r"^step 'b' investigates unknown service 'billing'; known services: "
        r"gateway, inventory, orders, payments$",
    ):
        build_graph(spec(planned("a"), planned("b", "logs", "billing")), ALERT, CATALOG, 5)


@pytest.mark.parametrize("bad_id", ["", "Metrics", "has space", "a" * 65])
def test_step_ids_must_be_slugs(bad_id: str) -> None:
    with pytest.raises(PlanError, match=r"is not a valid step id; use lower-case letters"):
        build_graph(spec(planned(bad_id)), ALERT, CATALOG, 5)


def test_cycles_are_invalid() -> None:
    with pytest.raises(PlanError, match=r"^dependency cycle: a -> b -> a$") as info:
        build_graph(
            spec(planned("a", "logs", "orders", "b"), planned("b", "metrics", "orders", "a")),
            ALERT,
            CATALOG,
            5,
        )
    assert info.value.__cause__ is not None


def test_unknown_dependencies_and_duplicates_are_invalid() -> None:
    with pytest.raises(PlanError, match="depends on unknown step 'x'"):
        build_graph(spec(planned("a", "logs", "orders", "x")), ALERT, CATALOG, 5)
    with pytest.raises(PlanError, match="'a' is used more than once"):
        build_graph(spec(planned("a"), planned("a", "logs")), ALERT, CATALOG, 5)


def test_max_steps_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_steps must be at least 1"):
        build_graph(spec(planned("a")), ALERT, CATALOG, 0)
    with pytest.raises(ValueError, match="max_steps must be at least 1"):
        default_plan(ALERT, CATALOG, 0)


def test_default_plan_covers_the_service_its_dependencies_and_code() -> None:
    plan = default_plan(ALERT, CATALOG, max_steps=10)
    assert [(s.id, s.kind, s.service, s.depends_on) for s in plan.steps] == [
        ("metrics-orders", "metrics", "orders", []),
        ("logs-orders", "logs", "orders", []),
        ("code-orders", "code", "orders", ["metrics-orders", "logs-orders"]),
        ("metrics-inventory", "metrics", "inventory", []),
        ("logs-inventory", "logs", "inventory", []),
        ("metrics-payments", "metrics", "payments", []),
        ("logs-payments", "logs", "payments", []),
    ]
    assert plan.rationale.startswith("Default plan")
    assert all(s.question for s in plan.steps)
    assert "orders" in plan.steps[0].question
    assert "inventory" in plan.steps[3].question
    graph = build_graph(plan, ALERT, CATALOG, 10)
    assert len(graph.steps) == 7


def test_default_plan_is_trimmed_to_the_step_budget_most_useful_first() -> None:
    assert [s.id for s in default_plan(ALERT, CATALOG, 4).steps] == [
        "metrics-orders",
        "logs-orders",
        "code-orders",
        "metrics-inventory",
    ]
    assert [s.id for s in default_plan(ALERT, CATALOG, 1).steps] == ["metrics-orders"]
    two = default_plan(ALERT, CATALOG, 2)
    assert len(build_graph(two, ALERT, CATALOG, 2).steps) == 2


def test_default_plan_for_an_uncatalogued_service_with_an_odd_name() -> None:
    alert = ALERT.model_copy(update={"service": "Billing API"})
    plan = default_plan(alert, CATALOG, 5)
    assert [s.id for s in plan.steps] == [
        "metrics-billing-api",
        "logs-billing-api",
        "code-billing-api",
    ]
    assert {s.service for s in plan.steps} == {"Billing API"}
    graph = build_graph(plan, alert, CATALOG, 5)
    assert graph.step("code-billing-api").inputs["service"] == "Billing API"


def test_default_plan_ids_for_a_name_starting_with_a_digit() -> None:
    alert = ALERT.model_copy(update={"service": "3ds"})
    assert default_plan(alert, CATALOG, 1).steps[0].id == "metrics-3ds"


def test_default_plan_ids_for_names_without_usable_characters_or_too_long() -> None:
    odd = ALERT.model_copy(update={"service": "!!!"})
    assert default_plan(odd, CATALOG, 1).steps[0].id == "metrics-service"
    long = ALERT.model_copy(update={"service": "a" * 50})
    assert default_plan(long, CATALOG, 1).steps[0].id == "metrics-" + "a" * 40
