"""Calibrated confidence, abstaining, category correction and the fix guard (ADR-0043)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from incidentpilot.domain.causal import Assessment, Hypothesis
from incidentpilot.domain.confidence import Certainty, calibrate, level
from incidentpilot.domain.findings import CausalRole, Evidence, Finding
from incidentpilot.domain.findings import RootCauseCategory as C
from incidentpilot.domain.ranking import RankingContext, rank
from incidentpilot.domain.review import RootCauseReport, build_report, reconcile

T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
DEPS = {
    "gateway": ("orders",),
    "orders": ("inventory", "payments"),
    "inventory": (),
    "payments": (),
}


def ctx(service: str = "orders", alert: str = "HighErrorRate") -> RankingContext:
    return RankingContext(
        alert_service=service,
        alert_start=T0,
        alert_name=alert,
        dependencies=DEPS,
        upstreams=frozenset({"inventory", "payments"}) if service == "orders" else frozenset(),
    )


def metric(service: str, kind: str, high: float, labels: str = "{}") -> Evidence:
    queries = {
        "errors": f'sum(rate(http_requests_total{{service="{service}",status=~"5.."}}[1m]))',
        "latency": "histogram_quantile(0.95, sum by (le) "
        f'(rate(http_request_duration_seconds_bucket{{service="{service}"}}[1m])))',
        "db": "histogram_quantile(0.95, sum by (le) "
        f'(rate(db_query_duration_seconds_bucket{{service="{service}"}}[1m])))',
        "deps": "sum by (target, reason) "
        f'(rate(dependency_errors_total{{service="{service}"}}[1m]))',
        "up": f'up{{service="{service}"}}',
    }
    low = 0.03 if kind == "latency" else 0.005 if kind == "db" else 0.0
    return Evidence(
        id=f"metric:{service}:{kind}:{labels}",
        source="prometheus",
        query=queries[kind],
        summary=f"{labels}: last {high}, min {low}, max {high}, mean {high / 2} over 60 points",
        observed_at=T0,
    )


def commit(service: str, minutes: int) -> Evidence:
    return Evidence(
        id=f"commit:{service}{minutes}",
        source="git",
        query=f"commits to {service} since {(T0 - timedelta(days=7)).isoformat()}",
        summary="abc1234 change",
        observed_at=T0 - timedelta(minutes=minutes),
    )


def finding(
    service: str,
    category: C | None,
    *evidence: Evidence,
    role: CausalRole | None = CausalRole.CAUSE,
    confidence: float = 0.9,
    contradicted: tuple[str, ...] = (),
) -> Finding:
    return Finding(
        step_id=f"metrics-{service}",
        claim=f"{service} is failing",
        service=service,
        category=category,
        role=role,
        confidence=confidence,
        evidence=evidence,
        contradicted_by=contradicted,
    )


# a cascade: payments fails, orders only fails because its calls to payments fail
PAYMENTS_ERRORS = metric("payments", "errors", 0.4)
ORDERS_ERRORS = metric("orders", "errors", 0.3)
ORDERS_CALLS = metric("orders", "deps", 1.5, '{reason="error",target="payments"}')
CASCADE = (PAYMENTS_ERRORS, ORDERS_ERRORS, ORDERS_CALLS)


def test_a_confident_claim_about_a_symptom_loses_to_the_real_cause() -> None:
    blames_orders = finding("orders", C.APPLICATION, ORDERS_ERRORS, confidence=0.95)
    names_payments = finding(
        "payments", C.APPLICATION, PAYMENTS_ERRORS, role=CausalRole.UNCERTAIN, confidence=0.6
    )

    before = build_report([blames_orders, names_payments], [], ctx())
    after = build_report([blames_orders, names_payments], [], ctx(), CASCADE)

    assert before.service == "orders"  # what the ranking did on the model's word alone
    assert after.service == "payments"
    assert after.certainty in {Certainty.HIGH, Certainty.MEDIUM}
    assert after.confidence > before.confidence
    assert after.telemetry is not None
    assert after.telemetry.is_symptom("orders")
    assert any("only fails because" in s for s in after.ranking[-1].signals)
    assert "What the metrics and logs show" in after.to_markdown()


def test_the_category_follows_the_telemetry_when_the_service_is_right() -> None:
    slow = metric("inventory", "db", 1.5)
    latency = metric("inventory", "latency", 1.6)
    claim = finding("inventory", C.APPLICATION, latency)

    report = build_report([claim], [], ctx("inventory", "HighLatency"), (slow, latency))

    assert report.category is C.DATABASE
    assert report.findings[0].claim == claim.claim  # the words stay the model's
    assert report.adjustments
    assert "application -> database" in report.adjustments[0]
    assert "Corrections from the telemetry" in report.to_markdown()


def test_reconcile_leaves_claims_alone_without_strong_telemetry() -> None:
    claim = finding("payments", C.APPLICATION, PAYMENTS_ERRORS)
    weak = Assessment(
        hypotheses=(Hypothesis(service="payments", category=C.CONFIG, support=0.5, reason="r"),)
    )
    assert reconcile([claim], weak) == ([claim], [])
    assert reconcile([claim], None) == ([claim], [])


def test_a_failing_dependency_with_no_telemetry_names_no_cause() -> None:
    blames_orders = finding("orders", C.APPLICATION, ORDERS_ERRORS)
    report = build_report([blames_orders], [], ctx(), (ORDERS_ERRORS, ORDERS_CALLS))

    assert not report.verified
    assert report.certainty is Certainty.INSUFFICIENT
    assert any("no metrics or logs" in r for r in report.insufficient_reasons)
    assert report.findings  # the evidence stays in the report
    markdown = report.to_markdown()
    assert "Insufficient evidence" in markdown
    assert "no metrics or logs" in markdown


def test_with_nothing_verified_the_report_still_says_what_is_missing() -> None:
    report = build_report([], [], ctx(), (ORDERS_ERRORS, ORDERS_CALLS))
    assert report.certainty is Certainty.INSUFFICIENT
    assert report.insufficient_reasons


def test_an_uncertain_claim_the_telemetry_backs_can_be_named() -> None:
    unsure = finding("payments", C.APPLICATION, PAYMENTS_ERRORS, role=CausalRole.UNCERTAIN)
    assert not build_report([unsure], [], ctx("payments")).verified
    assert build_report([unsure], [], ctx("payments"), (PAYMENTS_ERRORS,)).verified


def test_a_contradicted_claim_is_never_named_even_with_telemetry() -> None:
    disputed = finding("payments", C.APPLICATION, PAYMENTS_ERRORS, contradicted=("log:9",))
    report = build_report([disputed], [], ctx("payments"), (PAYMENTS_ERRORS,))
    assert not report.verified
    assert "disputed" in report.insufficient_reasons[0]


def test_the_model_number_is_kept_apart_from_the_calibrated_one() -> None:
    report = build_report(
        [finding("payments", C.APPLICATION, PAYMENTS_ERRORS, confidence=0.3)],
        [],
        ctx("payments"),
        (PAYMENTS_ERRORS,),
    )
    assert report.model_confidence == 0.3
    assert report.confidence > 0.75  # the metrics back it


# ---- calibration -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.9, Certainty.HIGH),
        (0.75, Certainty.HIGH),
        (0.6, Certainty.MEDIUM),
        (0.3, Certainty.LOW),
        (0.1, Certainty.INSUFFICIENT),
    ],
)
def test_levels(value: float, expected: Certainty) -> None:
    assert level(value) is expected


def test_telemetry_that_points_elsewhere_lowers_the_confidence() -> None:
    claim = finding("inventory", C.APPLICATION, metric("inventory", "errors", 0.2))
    elsewhere = Assessment(
        hypotheses=(Hypothesis(service="payments", category=C.CONFIG, support=0.9, reason="r"),)
    )
    unsure = Assessment(
        hypotheses=(
            Hypothesis(service="payments", category=C.CONFIG, support=0.8, reason="r"),
            Hypothesis(service="orders", category=C.CONFIG, support=0.78, reason="r"),
        )
    )
    findings, scores = rank([claim], None)
    pairs = list(zip(findings, scores, strict=True))
    unchecked = calibrate(pairs, None)
    against = calibrate(pairs, elsewhere)
    neither = calibrate(pairs, unsure)
    assert against.confidence < neither.confidence < unchecked.confidence
    assert "instead" in " ".join(against.reasons)
    assert "neither confirm" in " ".join(neither.reasons)


def test_a_close_second_explanation_and_a_contradiction_lower_the_confidence() -> None:
    a = finding("payments", C.APPLICATION, PAYMENTS_ERRORS)
    b = finding("inventory", C.DATABASE, metric("inventory", "db", 1.0))
    disputed = finding("payments", C.APPLICATION, PAYMENTS_ERRORS, contradicted=("x",))
    alone = calibrate(list(zip(*rank([a], None), strict=True)), None)
    close = calibrate(list(zip(*rank([a, b], None), strict=True)), None)
    against = calibrate(list(zip(*rank([disputed], None), strict=True)), None)
    assert close.confidence < alone.confidence
    assert "almost as well" in " ".join(close.reasons)
    assert against.confidence < alone.confidence


def test_a_symptom_with_no_hypothesis_left_is_marked_down() -> None:
    claim = finding("orders", C.APPLICATION, ORDERS_ERRORS)
    only_symptoms = Assessment(symptoms=("orders",))
    result = calibrate(list(zip(*rank([claim], None), strict=True)), only_symptoms)
    assert "only fails because" in " ".join(result.reasons)


# ---- the fix guard ---------------------------------------------------------------------------


def code_change_report(*evidence: Evidence, extra: tuple[Evidence, ...] = ()) -> RootCauseReport:
    claim = finding("payments", C.CODE_CHANGE, *evidence)
    return build_report([claim], [], ctx("payments"), (*evidence, *extra))


def test_a_certain_code_change_backed_by_a_commit_may_get_a_patch() -> None:
    report = code_change_report(PAYMENTS_ERRORS, commit("payments", 5))
    assert report.category is C.CODE_CHANGE
    assert report.may_propose_fix


def test_a_code_change_claim_without_a_commit_gets_no_patch() -> None:
    report = build_report(
        [finding("payments", C.CODE_CHANGE, PAYMENTS_ERRORS)], [], ctx("payments")
    )
    assert report.category is C.CODE_CHANGE
    assert not report.may_propose_fix


def test_a_code_change_on_a_symptom_gets_no_patch() -> None:
    claim = finding("orders", C.CODE_CHANGE, ORDERS_ERRORS, commit("orders", 5))
    report = build_report([claim], [], ctx(), (*CASCADE, commit("orders", 5)))
    assert report.service != "orders" or not report.may_propose_fix


def test_low_certainty_gets_no_patch_and_no_config_guidance() -> None:
    weak = finding(
        "payments", C.CODE_CHANGE, commit("payments", 5), role=CausalRole.CAUSE, confidence=0.0
    )
    other = finding("inventory", C.DATABASE, metric("inventory", "db", 1.0), confidence=0.0)
    elsewhere = (metric("inventory", "db", 1.0), metric("inventory", "latency", 1.2))
    report = build_report([weak, other], [], ctx("payments", "HighLatency"), elsewhere)
    if report.verified and report.service == "payments":
        assert not report.may_propose_fix
    config = build_report(
        [
            finding("payments", C.CONFIG, PAYMENTS_ERRORS, role=None, confidence=0.0),
            finding("inventory", C.DATABASE, metric("inventory", "db", 1.0), confidence=0.0),
        ],
        [],
        ctx("payments", "HighLatency"),
        elsewhere,
    )
    if config.certainty in (Certainty.LOW, Certainty.INSUFFICIENT):
        assert config.configuration_guidance is None
