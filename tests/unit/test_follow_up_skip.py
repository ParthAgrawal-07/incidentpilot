"""No follow-up round once the metrics already confirm a verified cause (ADR-0044)."""

from __future__ import annotations

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.agents.critic import CriticAgent, settles_without_follow_ups
from incidentpilot.domain.confidence import Certainty
from incidentpilot.domain.events import ClaimRejected
from incidentpilot.domain.findings import Evidence, RootCauseCategory
from incidentpilot.domain.llm import LLMTask
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import RootCauseReport
from incidentpilot.orchestrator.context import StepContext
from tests.unit.test_critic import (
    LOGS,
    T0,
    ev,
    finding,
    make_deps,
    report_of,
    round_one,
    verdicts,
    with_ranking_input,
)

ERRORS = Evidence(
    id="metric:payments-errors",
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
).model_dump(mode="json")


def first_round(*, with_metrics: bool) -> StepContext:
    metrics = (ERRORS,) if with_metrics else ()
    cause = finding(
        "Payments fails a third of its charges.",
        ev("log:1"),
        *metrics,
        category=RootCauseCategory.APPLICATION,
    )
    doubtful = finding("A cache refresh failed.", ev("log:2"), confidence=0.5)
    store = (ev("log:1"), ev("log:2"), *metrics)
    return with_ranking_input(round_one({LOGS.id: (cause, doubtful)}, store), CONTEXT)


async def test_a_confirmed_cause_needs_no_follow_up_round() -> None:
    events = InMemoryEventSink()
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"), (1, "unsupported"))]})

    result = await CriticAgent(make_deps(llm, events))(first_round(with_metrics=True))

    assert result.new_steps == ()  # neither follow-ups nor a recheck
    report = report_of(result)
    assert report.service == "payments"
    assert report.certainty is Certainty.HIGH
    [skipped] = report.rejected_claims
    assert "not followed up" in skipped.reason
    assert any(isinstance(e, ClaimRejected) for e in events.events)


async def test_without_metrics_behind_it_the_doubtful_claim_is_followed_up() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"), (1, "unsupported"))]})

    result = await CriticAgent(make_deps(llm))(first_round(with_metrics=False))

    assert {s.action for s in result.new_steps} == {"logs", "critic"}
    assert "report" not in result.output


def test_only_a_certain_telemetry_backed_report_settles() -> None:
    assert not settles_without_follow_ups(RootCauseReport(root_cause=None))
    unchecked = RootCauseReport(root_cause="x", service="payments", certainty=Certainty.HIGH)
    assert not settles_without_follow_ups(unchecked)
