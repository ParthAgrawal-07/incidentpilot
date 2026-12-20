"""Planner: alert plus catalog in, validated TaskGraph out; retry once, then the default plan."""

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.agents.planner import Plan, Planner, PlanSource
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import unquote
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.llm import LLMRequest, LLMTask, LLMUnavailableError, ModelPrice
from incidentpilot.domain.memory import PastIncident
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import PlanSpec, default_plan
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.recurrence import Precedent
from incidentpilot.domain.review import PAST_INPUT, RANKING_INPUT
from incidentpilot.domain.run import RunStatus

NOW = datetime(2026, 12, 15, 20, 5, tzinfo=UTC)
ALERT = Alert(
    name="HighErrorRate",
    service="orders",
    severity=Severity.CRITICAL,
    summary="5xx above 5%",
    starts_at=datetime(2026, 12, 15, 20, 0, tzinfo=UTC),
)
CATALOG = ServiceCatalog.of(
    ServiceInfo(name="orders", depends_on=("payments",), description="Takes orders"),
    ServiceInfo(name="payments", description="Charges cards"),
)
GOOD: dict[str, Any] = {
    "rationale": "Errors on orders; payments is its only upstream.",
    "steps": [
        {"id": "metrics-orders", "kind": "metrics", "service": "orders", "question": "5xx?"},
        {"id": "logs-payments", "kind": "logs", "service": "payments", "question": "errors?"},
        {
            "id": "code-orders",
            "kind": "code",
            "service": "orders",
            "question": "What changed?",
            "depends_on": ["metrics-orders", "logs-payments"],
        },
    ],
}
CYCLIC: dict[str, Any] = {
    "steps": [
        {"id": "a", "kind": "logs", "service": "orders", "depends_on": ["b"]},
        {"id": "b", "kind": "metrics", "service": "orders", "depends_on": ["a"]},
    ]
}
UNKNOWN_KIND: dict[str, Any] = {"steps": [{"id": "t", "kind": "traces", "service": "orders"}]}


def planner(llm: FakeLLM, max_steps: int = 5) -> Planner:
    """A planner without the review step, so tests see only the investigation it planned."""
    return Planner(llm, PromptRegistry(), max_steps=max_steps, review=False)


async def test_a_valid_plan_is_used_as_is() -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    plan = await planner(llm).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.MODEL
    assert plan.graph.topological_order() == ("logs-payments", "metrics-orders", "code-orders")
    assert plan.rationale == GOOD["rationale"]
    assert plan.problems == ()
    assert plan.prompt == "planner/v3"
    assert len(llm.requests) == 1


async def test_the_request_asks_for_a_plan_with_the_rules_and_the_alert() -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    await planner(llm, max_steps=4).plan(ALERT, CATALOG)
    request: LLMRequest[Any] = llm.requests[0]
    assert request.task is LLMTask.PLAN
    assert request.schema_ is PlanSpec
    system, user = request.messages
    assert system.role == "system"
    assert "Use at most 4 steps." in system.content
    assert "Use only these step kinds: logs, metrics, code." in system.content
    assert "Investigate only these services: orders, payments." in system.content
    assert user.role == "user"
    sent = json.loads(unquote(user.content))
    assert sent["alert"]["name"] == "HighErrorRate"
    assert sent["alert"]["service"] == "orders"
    assert sent["services"] == [
        {"name": "orders", "description": "Takes orders", "calls": ["payments"]},
        {"name": "payments", "description": "Charges cards", "calls": []},
    ]


async def test_a_cyclic_plan_is_retried_once_with_the_error() -> None:
    llm = FakeLLM({LLMTask.PLAN: [CYCLIC, GOOD]})
    plan = await planner(llm).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.RETRY
    assert plan.problems == ("dependency cycle: a -> b -> a",)
    assert len(plan.graph.steps) == 3
    retry = llm.requests[1]
    assert [m.role for m in retry.messages] == ["system", "user", "assistant", "user"]
    assert json.loads(retry.messages[2].content)["steps"][0]["id"] == "a"
    assert "dependency cycle: a -> b -> a" in retry.messages[3].content
    assert "corrected plan" in retry.messages[3].content


async def test_two_invalid_plans_fall_back_to_the_default_plan(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM({LLMTask.PLAN: [UNKNOWN_KIND, CYCLIC]})
    with caplog.at_level(logging.WARNING, logger="incidentpilot.agents.planner"):
        plan = await planner(llm).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.FALLBACK
    assert len(llm.requests) == 2
    assert plan.problems[0].startswith("step 't' has unknown kind 'traces'")
    assert plan.problems[1] == "dependency cycle: a -> b -> a"
    expected = default_plan(ALERT, CATALOG, 5)
    assert plan.graph.ids == {s.id for s in expected.steps}
    assert plan.rationale == expected.rationale
    assert "falling back to the default plan" in caplog.text


async def test_a_plan_over_the_step_budget_is_retried() -> None:
    too_many = {"steps": [{"id": f"s{i}", "kind": "logs", "service": "orders"} for i in range(6)]}
    llm = FakeLLM({LLMTask.PLAN: [too_many, GOOD]})
    plan = await planner(llm, max_steps=5).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.RETRY
    assert plan.problems == ("the plan has 6 steps; at most 5 are allowed",)


async def test_a_failed_model_call_falls_back_without_a_retry() -> None:
    llm = FakeLLM({LLMTask.PLAN: [LLMUnavailableError("all models are rate limited")]})
    plan = await planner(llm).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.FALLBACK
    assert plan.problems == ("the model call failed: all models are rate limited",)
    assert len(llm.requests) == 1


async def test_a_failed_retry_falls_back() -> None:
    llm = FakeLLM({LLMTask.PLAN: [CYCLIC, LLMUnavailableError("down")]})
    plan = await planner(llm).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.FALLBACK
    assert plan.problems == ("dependency cycle: a -> b -> a", "the model call failed: down")


async def test_usage_adds_up_every_call() -> None:
    price = ModelPrice(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))
    llm = FakeLLM({LLMTask.PLAN: [CYCLIC, GOOD]}, price=price)
    plan = await planner(llm).plan(ALERT, CATALOG)
    one_call = 100 + 50
    assert plan.usage == Usage(tokens=2 * one_call, cost_usd=2 * Decimal("0.0002"))


async def test_start_run_records_the_prompt_and_the_planning_cost() -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    plan = await planner(llm).plan(ALERT, CATALOG)
    budget = Budget(max_steps=10)
    run = plan.start_run(created_at=NOW, budget=budget)
    assert run.graph == plan.graph
    assert run.prompts == ("planner/v3",)
    assert run.usage == plan.usage
    assert run.budget == budget
    assert run.status is RunStatus.PENDING
    chosen = uuid4()
    assert plan.start_run(created_at=NOW, run_id=chosen).id == chosen


def test_max_steps_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_steps must be at least 1"):
        Planner(FakeLLM(), PromptRegistry(), max_steps=0)


async def test_a_pinned_prompt_version_is_used(tmp_path: Any) -> None:
    for version in (1, 2):
        folder = tmp_path / "planner"
        folder.mkdir(exist_ok=True)
        (folder / f"v{version}.md").write_text(f"v{version} $kinds $services $max_steps")
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    plan = await Planner(llm, PromptRegistry(tmp_path), prompt_version=1).plan(ALERT, CATALOG)
    assert plan.prompt == "planner/v1"
    assert llm.requests[0].messages[0].content.startswith("v1 ")
    assert isinstance(plan, Plan)


async def test_every_plan_ends_with_the_critics_review_by_default() -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    plan = await Planner(llm, PromptRegistry(), max_steps=5).plan(ALERT, CATALOG)
    critic = plan.graph.step("critic")
    assert critic.action == "critic"
    assert critic.join is True
    assert critic.depends_on == {"logs-payments", "metrics-orders", "code-orders"}
    assert plan.graph.topological_order()[-1] == "critic"


async def test_the_fallback_plan_is_reviewed_too() -> None:
    llm = FakeLLM({LLMTask.PLAN: [LLMUnavailableError("down")]})
    plan = await Planner(llm, PromptRegistry(), max_steps=3).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.FALLBACK
    assert plan.graph.step("critic").depends_on == plan.graph.ids - {"critic"}


async def test_the_review_step_carries_what_the_ranking_needs_about_the_incident() -> None:
    for llm in (
        FakeLLM({LLMTask.PLAN: [GOOD]}),
        FakeLLM({LLMTask.PLAN: [LLMUnavailableError("x")]}),
    ):
        plan = await Planner(llm, PromptRegistry(), max_steps=5).plan(ALERT, CATALOG)
        raw = plan.graph.step("critic").inputs[RANKING_INPUT]
        assert RankingContext.model_validate(raw) == RankingContext(
            alert_service="orders",
            alert_start=ALERT.starts_at,
            upstreams=frozenset({"payments"}),
            alert_name=ALERT.name,
            dependencies={name: CATALOG.dependencies(name) for name in CATALOG.names},
        )


# ---------- similar past incidents (IP-18) ----------


class StubMemory:
    def __init__(self, found: list[PastIncident] | None = None, error: bool = False) -> None:
        self.found = found or []
        self.error = error
        self.asked: list[tuple[str, int]] = []

    async def remember(self, incident: PastIncident) -> None:
        raise AssertionError("the planner never remembers")

    async def similar(self, alert: Alert, limit: int) -> list[PastIncident]:
        self.asked.append((alert.name, limit))
        if self.error:
            raise RuntimeError("index down")
        return self.found[:limit]


PAST = PastIncident(
    id="incident:42",
    alert="HighErrorRate",
    service="orders",
    summary="5xx after a deploy",
    root_cause="a null check removed in the last commit",
    category="code_change",
    score=0.71,
)


async def test_similar_past_incidents_are_shown_to_the_model_and_recorded() -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    memory = StubMemory([PAST])
    plan = await Planner(llm, PromptRegistry(), review=False, memory=memory, similar_limit=2).plan(
        ALERT, CATALOG
    )
    assert memory.asked == [("HighErrorRate", 2)]
    assert plan.similar_incidents == ("incident:42",)
    system, user = llm.requests[0].messages
    assert "similar_past_incidents" in system.content
    sent = json.loads(unquote(user.content))
    assert sent["similar_past_incidents"] == [
        {
            "alert": "HighErrorRate",
            "service": "orders",
            "summary": "5xx after a deploy",
            "root_cause": "a null check removed in the last commit",
            "similarity": 0.71,
            "provenance": "critic",
        }
    ]


async def test_the_fallback_plan_records_the_similar_incidents_too() -> None:
    llm = FakeLLM({LLMTask.PLAN: [UNKNOWN_KIND, UNKNOWN_KIND]})
    plan = await Planner(llm, PromptRegistry(), review=False, memory=StubMemory([PAST])).plan(
        ALERT, CATALOG
    )
    assert plan.source is PlanSource.FALLBACK
    assert plan.similar_incidents == ("incident:42",)


async def test_no_memory_or_no_matches_leave_the_message_unchanged() -> None:
    for memory in (None, StubMemory([])):
        llm = FakeLLM({LLMTask.PLAN: [GOOD]})
        plan = await Planner(llm, PromptRegistry(), review=False, memory=memory).plan(
            ALERT, CATALOG
        )
        assert plan.similar_incidents == ()
        assert "similar_past_incidents" not in json.loads(
            unquote(llm.requests[0].messages[1].content)
        )


async def test_a_zero_limit_skips_the_memory() -> None:
    memory = StubMemory([PAST])
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    await Planner(llm, PromptRegistry(), review=False, memory=memory, similar_limit=0).plan(
        ALERT, CATALOG
    )
    assert memory.asked == []


async def test_a_memory_failure_never_stops_planning(caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    with caplog.at_level(logging.WARNING):
        plan = await Planner(
            llm, PromptRegistry(), review=False, memory=StubMemory(error=True)
        ).plan(ALERT, CATALOG)
    assert plan.source is PlanSource.MODEL
    assert plan.similar_incidents == ()
    assert "planner: incident memory failed for HighErrorRate" in caplog.messages


@pytest.mark.parametrize(
    "budget", [Budget(max_tokens=0), Budget(max_cost_usd=Decimal(0)), Budget(max_wall_s=0)]
)
async def test_empty_budget_skips_model(budget: Budget) -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD]})
    result = await planner(llm).plan(ALERT, CATALOG, budget)
    assert result.source is PlanSource.FALLBACK
    assert not llm.requests


async def test_no_retry_after_planner_reaches_token_cap() -> None:
    llm = FakeLLM({LLMTask.PLAN: [CYCLIC, GOOD]})
    result = await planner(llm).plan(ALERT, CATALOG, Budget(max_tokens=150))
    assert len(llm.requests) == 1
    assert result.usage.tokens == 150


async def test_template_route_avoids_planning_call() -> None:
    llm = FakeLLM()
    plan = await Planner(llm, PromptRegistry(), template_alerts=frozenset({ALERT.name})).plan(
        ALERT, CATALOG
    )
    assert not llm.requests
    assert plan.source is PlanSource.TEMPLATE
    assert "critic" in plan.graph.ids


async def test_the_review_step_carries_the_similar_incidents_to_compare_with() -> None:
    """ADR-0045: the critic's report is compared with the incidents the planner found."""
    for llm in (
        FakeLLM({LLMTask.PLAN: [GOOD]}),
        FakeLLM({LLMTask.PLAN: [LLMUnavailableError("x")]}),
    ):
        plan = await Planner(llm, PromptRegistry(), memory=StubMemory([PAST])).plan(ALERT, CATALOG)
        raw = plan.graph.step("critic").inputs[PAST_INPUT]
        assert isinstance(raw, list)
        assert [Precedent.model_validate(p) for p in raw] == [PAST.precedent()]
