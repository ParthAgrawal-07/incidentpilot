"""Ranking root-cause candidates by causal evidence (IP-32): each signal, and an example."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.findings import CausalRole, Evidence, Finding, RootCauseCategory
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ranking import (
    BEFORE_ALERT_POINTS,
    CONTRADICTED_POINTS,
    DEPLOY_POINTS,
    SOURCE_POINTS,
    UPSTREAM_POINTS,
    RankingContext,
    rank,
    score,
    upstreams,
)

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CATALOG = ServiceCatalog.of(
    ServiceInfo(name="gateway", depends_on=("orders",)),
    ServiceInfo(name="orders", depends_on=("inventory", "payments")),
    ServiceInfo(name="inventory"),
    ServiceInfo(name="payments"),
)
ALERT = Alert(
    name="HighLatency", service="gateway", severity=Severity.WARNING, summary="slow", starts_at=T0
)
CONTEXT = RankingContext.of(ALERT, CATALOG)


def ev(cid: str, source: str = "loki", minutes: int = 1) -> Evidence:
    return Evidence(
        id=cid, source=source, query="q", summary=cid, observed_at=T0 + timedelta(minutes=minutes)
    )


def finding(
    service: str = "gateway",
    *evidence: Evidence,
    role: CausalRole | None = CausalRole.CAUSE,
    confidence: float = 0.5,
    contradicted_by: tuple[str, ...] = (),
) -> Finding:
    return Finding(
        step_id=f"logs-{service}",
        claim=f"{service} is at fault",
        service=service,
        category=RootCauseCategory.DATABASE,
        confidence=confidence,
        evidence=evidence or (ev("log:1"),),
        role=role,
        contradicted_by=contradicted_by,
    )


def test_upstreams_follow_dependencies_through_other_services() -> None:
    assert upstreams(CATALOG, "gateway") == {"orders", "inventory", "payments"}
    assert upstreams(CATALOG, "orders") == {"inventory", "payments"}
    assert upstreams(CATALOG, "payments") == frozenset()
    assert upstreams(CATALOG, "unknown") == frozenset()
    assert CONTEXT.alert_start == T0


def test_a_cause_outranks_a_symptom_outranks_nothing_said() -> None:
    cause = score(finding(role=CausalRole.CAUSE), CONTEXT).score
    unknown = score(finding(role=None), CONTEXT).score
    symptom = score(finding(role=CausalRole.SYMPTOM), CONTEXT).score
    assert cause > unknown > symptom


def test_each_signal_adds_its_points_and_says_so() -> None:
    plain = score(finding("gateway", ev("log:1")), CONTEXT)
    cases = {
        "independent source": (
            finding("gateway", ev("log:1"), ev("m:1", "prometheus")),
            SOURCE_POINTS,
        ),
        "before the alert": (finding("gateway", ev("log:1", minutes=-1)), BEFORE_ALERT_POINTS),
        "depends on payments": (finding("payments", ev("log:1")), UPSTREAM_POINTS),
        "contradicted by log:2": (
            finding("gateway", ev("log:1"), contradicted_by=("log:2",)),
            CONTRADICTED_POINTS,
        ),
    }
    for words, (other, points) in cases.items():
        scored = score(other, CONTEXT)
        assert scored.score - plain.score == points, words
        assert any(words in s for s in scored.signals), (words, scored.signals)


def test_a_code_change_before_the_alert_counts_as_a_recent_deployment() -> None:
    before = finding("gateway", ev("commit:1", "git", minutes=-30))
    after = finding("gateway", ev("commit:1", "git", minutes=30))
    gained = score(before, CONTEXT).score - score(after, CONTEXT).score
    assert gained == DEPLOY_POINTS + BEFORE_ALERT_POINTS
    assert any("recent change" in s for s in score(before, CONTEXT).signals)


def test_without_a_context_only_the_finding_s_own_signals_count() -> None:
    signals = score(finding("payments", ev("log:1", minutes=-5)), None).signals
    assert not any("before the alert" in s or "depends on" in s for s in signals)


def test_the_upstream_cause_beats_a_more_confident_symptom_at_the_alerting_service() -> None:
    symptom = finding("gateway", ev("log:9"), role=CausalRole.SYMPTOM, confidence=0.95)
    cause = finding(
        "payments",
        ev("log:2", minutes=-2),
        ev("metric:2", "prometheus", minutes=-1),
        role=CausalRole.CAUSE,
        confidence=0.6,
    )
    ranked, scores = rank([symptom, cause], CONTEXT)
    assert [f.service for f in ranked] == ["payments", "gateway"]
    assert [s.claim for s in scores] == [f.claim for f in ranked]


def test_a_claim_the_critic_gave_no_role_never_beats_a_cause() -> None:
    """Seen live: "no commits were made" had every bonus and tied with the real cause."""
    nothing_changed = finding(
        "payments", ev("git:1", "git", minutes=-60), role=None, confidence=0.9
    )
    cause = finding("payments", ev("log:1", minutes=1), role=CausalRole.CAUSE, confidence=0.4)
    assert score(nothing_changed, CONTEXT).score > score(cause, CONTEXT).score
    ordered, _ = rank([nothing_changed, cause], CONTEXT)
    assert ordered == [cause, nothing_changed]


def test_a_contradicted_cause_gets_no_head_start() -> None:
    doubted = finding("payments", role=CausalRole.CAUSE, contradicted_by=("metric:1",))
    backed = finding(
        "payments",
        ev("log:2", minutes=-1),
        ev("metric:2", "prometheus"),
        role=CausalRole.CONTRIBUTOR,
    )
    assert rank([doubted, backed], CONTEXT)[0][0] == backed
