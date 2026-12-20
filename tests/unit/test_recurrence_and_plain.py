"""Past-incident comparison and the plain summary (ADR-0045)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.agents.critic import CriticAgent
from incidentpilot.domain.confidence import Certainty
from incidentpilot.domain.early_exit import with_early_review
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.llm import LLMTask
from incidentpilot.domain.memory import PastIncident
from incidentpilot.domain.plain import explain
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.recurrence import Precedent, compare
from incidentpilot.domain.review import (
    PAST_INPUT,
    RANKING_INPUT,
    build_report,
    plan_follow_ups,
    review_step,
    with_review,
)
from tests.unit.test_critic import LOGS, ev, finding, make_deps, report_of, round_one, verdicts

T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
C = RootCauseCategory


def precedent(pid: str, service: str, category: str, score: float = 0.5, **kw: str) -> Precedent:
    return Precedent(
        id=pid,
        service=service,
        category=category,
        root_cause=f"{service} {category}",
        score=score,
        **kw,  # type: ignore[arg-type]
    )


# ---- compare ---------------------------------------------------------------------------------


def test_the_same_fault_in_the_same_service_is_a_recurrence() -> None:
    past = [
        precedent("a", "payments", "config", 0.4),
        precedent("b", "payments", "config", 0.9, provenance="human"),
        precedent("c", "orders", "config"),
        precedent("d", "payments", "database"),
        precedent("e", "inventory", "network"),
    ]
    found = compare("payments", C.CONFIG, past)
    assert [p.id for p in found.same] == ["b", "a"]  # most similar first
    assert {p.id for p in found.related} == {"c", "d"}
    assert found.recurring
    assert found.confirmed_by_a_person
    sentence = found.sentence("payments") or ""
    assert "2 times before" in sentence
    assert "A person confirmed" in sentence


def test_one_earlier_incident_and_related_only() -> None:
    once = compare("payments", C.CONFIG, [precedent("a", "payments", "config")])
    assert "once before" in (once.sentence("payments") or "")
    assert not once.confirmed_by_a_person
    related = compare("payments", C.CONFIG, [precedent("c", "orders", "config")])
    assert not related.recurring
    assert (related.sentence("payments") or "").startswith("A related past incident in orders")
    assert compare("payments", C.CONFIG, []).sentence("payments") is None
    assert compare(None, None, [precedent("a", "payments", "config")]).same == ()


def test_a_past_incident_turns_into_a_precedent() -> None:
    incident = PastIncident(
        id="incident:1",
        alert="HighErrorRate",
        service="payments",
        root_cause="x" * 900,
        category="config",
        provenance="human",
        score=0.8,
    )
    found = incident.precedent()
    assert (found.id, found.service, found.category, found.provenance, found.score) == (
        "incident:1",
        "payments",
        "config",
        "human",
        0.8,
    )
    assert len(found.root_cause) == 500


# ---- the report ------------------------------------------------------------------------------

ERRORS = Evidence(
    id="metric:e",
    source="prometheus",
    query='sum(rate(http_requests_total{service="payments",status=~"5.."}[1m]))',
    summary="{}: last 0.4, min 0, max 0.4, mean 0.2 over 60 points",
    observed_at=T0,
)
CONTEXT = RankingContext(
    alert_service="payments",
    alert_start=T0,
    alert_name="HighErrorRate",
    dependencies={"payments": ()},
)


def claim(category: RootCauseCategory = C.APPLICATION) -> Finding:
    return Finding(
        step_id="metrics-payments",
        claim="Payments fails.",
        service="payments",
        category=category,
        confidence=0.8,
        evidence=(ERRORS,),
    )


def test_the_report_says_when_the_fault_came_back() -> None:
    report = build_report(
        [claim()], [], CONTEXT, (ERRORS,), [precedent("a", "payments", "application")]
    )
    assert report.recurrence is not None
    assert report.recurrence.recurring
    assert report.plain is not None
    assert "once before" in (report.plain.seen_before or "")
    markdown = report.to_markdown()
    assert "## In short" in markdown
    assert "**Seen before:**" in markdown


def test_without_precedents_there_is_no_comparison_but_still_a_plain_summary() -> None:
    report = build_report([claim()], [], CONTEXT, (ERRORS,))
    assert report.recurrence is None
    assert report.plain is not None
    assert report.plain.how_sure.startswith("Confident")
    assert "payments itself is failing" in report.plain.what_happened.lower()


def test_an_empty_report_explains_that_nothing_could_be_named() -> None:
    report = build_report([], [], CONTEXT)
    assert report.plain is not None
    assert report.plain.how_sure == "Not enough evidence to name a cause."


# ---- plain wording ---------------------------------------------------------------------------


@pytest.mark.parametrize("category", list(C))
def test_every_kind_of_fault_has_words(category: RootCauseCategory) -> None:
    text = explain("payments", category, Certainty.HIGH)
    assert "payments" in text.what_happened.lower()
    assert "payments" in text.what_to_do


def test_a_low_certainty_cause_gets_no_production_step() -> None:
    text = explain("payments", C.RESOURCE, Certainty.LOW)
    assert "Restart" not in text.what_to_do
    assert "only a lead" in text.what_to_do
    assert text.how_sure.startswith("Unsure")


def test_a_proposed_fix_is_mentioned_and_insufficient_reasons_are_given() -> None:
    assert (
        "waiting for approval"
        in explain("payments", C.CODE_CHANGE, Certainty.HIGH, fix_proposed=True).what_to_do
    )
    thin = explain(None, None, Certainty.INSUFFICIENT, insufficient=["payments has no metrics"])
    assert "payments has no metrics" in thin.what_happened
    assert "does not point at one" in explain(None, None, None).what_happened


# ---- every round of the critic keeps the precedents ------------------------------------------


def test_the_precedents_ride_on_every_critic_round() -> None:
    past = [precedent("a", "payments", "application")]
    step = review_step("critic", {"logs-payments"}, CONTEXT, past)
    assert step.inputs[PAST_INPUT] == [past[0].model_dump(mode="json")]
    assert PAST_INPUT not in review_step("critic", {"x"}).inputs
    _, _, steps = plan_follow_ups(step, [(claim(), "weak")], {"metrics-payments": LOGS})
    recheck = steps[-1]
    assert recheck.inputs[PAST_INPUT] == step.inputs[PAST_INPUT]
    assert recheck.inputs[RANKING_INPUT] == step.inputs[RANKING_INPUT]


def test_the_early_critic_keeps_the_precedents_too() -> None:
    past = [precedent("a", "payments", "application")]
    graph = TaskGraph.of(
        Step(id="logs-payments", action="logs", inputs={"service": "payments"}),
        Step(id="logs-orders", action="logs", inputs={"service": "orders"}),
    )
    reviewed = with_review(graph, CONTEXT, past)
    early = with_early_review(reviewed, "payments", 0.85)
    critic = next(s for s in early.steps if s.id.startswith("critic-early"))
    assert critic.inputs[PAST_INPUT] == [past[0].model_dump(mode="json")]


async def test_the_critic_compares_its_report_with_the_precedents() -> None:
    found = finding("Payments fails.", ev("log:1"))
    ctx = round_one({LOGS.id: (found,)}, (ev("log:1"),))
    inputs = {
        **ctx.step.inputs,
        PAST_INPUT: [precedent("a", "payments", "database").model_dump(mode="json"), {"bad": 1}],
    }
    ctx = replace(ctx, step=ctx.step.model_copy(update={"inputs": inputs}))
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"))]})
    report = report_of(await CriticAgent(make_deps(llm))(ctx))
    assert report.recurrence is not None
    assert [p.id for p in report.recurrence.same] == ["a"]  # the unreadable one is left out
