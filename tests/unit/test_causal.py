"""Telling causes from symptoms, and the kind of fault, from telemetry alone (ADR-0043)."""

from __future__ import annotations

from datetime import UTC, datetime

from incidentpilot.domain.causal import Assessment, Hypothesis, assess, insufficient
from incidentpilot.domain.findings import RootCauseCategory as C
from incidentpilot.domain.telemetry import Coverage, Signal, SignalKind, Telemetry

T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
DEPS = {
    "gateway": ("orders",),
    "orders": ("inventory", "payments"),
    "inventory": (),
    "payments": (),
}
K = SignalKind


def sig(service: str, kind: SignalKind, target: str | None = None, weight: float = 1.0) -> Signal:
    return Signal(
        service=service,
        kind=kind,
        evidence_id=f"e:{service}:{kind.value}:{target}",
        at=T0,
        target=target,
        weight=weight,
    )


def telemetry(*signals: Signal, silent: tuple[str, ...] = ()) -> Telemetry:
    seen = {s.service for s in signals} | {"gateway", "orders", "inventory", "payments"}
    looked = frozenset(seen - set(silent))
    return Telemetry(
        signals=signals,
        coverage=Coverage(metrics=looked, logs=looked, scraped=frozenset(seen)),
    )


def top(t: Telemetry, alert: str = "HighErrorRate", service: str = "orders") -> Hypothesis:
    found = assess(t, alert, service, DEPS)
    assert found.top is not None, found
    return found.top


def test_each_signal_decides_its_own_category() -> None:
    cases = [
        ((sig("payments", K.DOWN),), C.AVAILABILITY),
        ((sig("payments", K.ERRORS), sig("payments", K.RECENT_CHANGE)), C.CODE_CHANGE),
        ((sig("payments", K.ERRORS), sig("payments", K.CONFIG_ERROR)), C.CONFIG),
        ((sig("payments", K.MEMORY_GROWTH),), C.RESOURCE),
        ((sig("payments", K.LATENCY), sig("payments", K.DB_LATENCY)), C.DATABASE),
        ((sig("payments", K.ERRORS),), C.APPLICATION),
        ((sig("payments", K.LATENCY),), C.APPLICATION),
    ]
    for signals, category in cases:
        assert top(telemetry(*signals), service="payments").category is category, signals


def test_a_bad_commit_beats_the_config_error_it_causes() -> None:
    found = top(
        telemetry(
            sig("payments", K.ERRORS),
            sig("payments", K.CONFIG_ERROR),
            sig("payments", K.RECENT_CHANGE),
        ),
        service="payments",
    )
    assert found.category is C.CODE_CHANGE


def test_a_caller_failing_because_its_dependency_fails_is_a_symptom() -> None:
    t = telemetry(
        sig("orders", K.ERRORS),
        sig("orders", K.DEPENDENCY_ERRORS, "payments"),
        sig("gateway", K.ERRORS),
        sig("gateway", K.DEPENDENCY_ERRORS, "orders"),
        sig("payments", K.ERRORS),
    )
    found = assess(t, "HighErrorRate", "gateway", DEPS)
    assert [(h.service, h.category) for h in found.hypotheses] == [("payments", C.APPLICATION)]
    assert set(found.symptoms) == {"orders", "gateway"}
    assert found.is_symptom("gateway")
    assert not found.is_symptom("payments")
    assert found.decisive


def test_latency_inherited_from_a_slow_dependency_is_a_symptom() -> None:
    t = telemetry(
        sig("orders", K.LATENCY),
        sig("inventory", K.LATENCY),
        sig("inventory", K.DB_LATENCY),
    )
    assert top(t, "HighLatency").service == "inventory"
    assert top(t, "HighLatency").category is C.DATABASE


def test_a_recent_deploy_on_a_symptom_does_not_make_it_the_cause() -> None:
    t = telemetry(
        sig("orders", K.ERRORS),
        sig("orders", K.RECENT_CHANGE),
        sig("orders", K.DEPENDENCY_ERRORS, "payments"),
        sig("payments", K.ERRORS),
    )
    assert (top(t).service, top(t).category) == ("payments", C.APPLICATION)


def test_slow_queries_of_its_own_keep_a_caller_a_cause() -> None:
    t = telemetry(
        sig("orders", K.LATENCY),
        sig("orders", K.DB_LATENCY),
        sig("inventory", K.LATENCY),
    )
    found = assess(t, "HighLatency", "orders", DEPS)
    assert {(h.service, h.category) for h in found.hypotheses} == {
        ("orders", C.DATABASE),
        ("inventory", C.APPLICATION),
    }


def test_timeouts_to_a_healthy_dependency_are_a_network_fault_at_either_end() -> None:
    t = telemetry(sig("orders", K.ERRORS), sig("orders", K.DEPENDENCY_TIMEOUT, "inventory"))
    found = assess(t, "HighErrorRate", "orders", DEPS)
    lead = found.top
    assert lead is not None
    assert (lead.service, lead.category, lead.also) == ("orders", C.NETWORK, ("inventory",))
    assert found.agrees("inventory", C.NETWORK) == lead.support
    assert found.for_service("inventory") == lead
    assert found.agrees("inventory", C.APPLICATION) == 0.0


def test_a_failing_dependency_with_no_telemetry_leaves_too_little_evidence() -> None:
    t = telemetry(
        sig("orders", K.ERRORS),
        sig("orders", K.DEPENDENCY_ERRORS, "payments"),
        silent=("payments",),
    )
    found = assess(t, "HighErrorRate", "orders", DEPS)
    assert found.hypotheses == ()
    assert found.silent == ("payments",)
    assert "no metrics or logs" in (insufficient(found, "orders") or "")


def test_a_slow_caller_of_a_dependency_that_went_quiet_cannot_be_judged() -> None:
    t = telemetry(sig("orders", K.LATENCY), silent=("inventory",))
    found = assess(t, "HighLatency", "orders", DEPS)
    assert found.hypotheses == ()
    assert found.is_symptom("orders")
    assert insufficient(found, "orders") is not None


def test_the_signal_behind_the_alert_wins_when_two_faults_are_active() -> None:
    t = telemetry(
        sig("payments", K.ERRORS),
        sig("inventory", K.LATENCY),
        sig("inventory", K.DB_LATENCY),
    )
    assert top(t, "HighErrorRate", "gateway").service == "payments"
    assert top(t, "HighLatency", "gateway").service == "inventory"


def test_a_cause_seen_only_in_log_lines_is_less_certain() -> None:
    metric = top(telemetry(sig("payments", K.ERRORS)), service="payments")
    logged = top(telemetry(sig("payments", K.ERRORS, weight=0.6)), service="payments")
    assert logged.support < metric.support


def test_a_dependency_call_alone_with_no_failing_target_is_not_a_hypothesis() -> None:
    # Calls fail with errors (not timeouts) while the target looks healthy: no kind of fault
    # can be named from that alone.
    t = telemetry(sig("orders", K.DEPENDENCY_ERRORS, "payments"))
    assert assess(t, "HighErrorRate", "orders", DEPS).hypotheses == ()


def test_healthy_telemetry_has_nothing_to_say() -> None:
    found = assess(telemetry(sig("payments", K.RECENT_CHANGE)), "HighErrorRate", "payments", DEPS)
    assert found == Assessment()
    assert found.top is None
    assert not found.decisive
    assert insufficient(found, "payments") is None
    assert found.for_service(None) is None


def test_two_close_hypotheses_are_not_decisive() -> None:
    close = Assessment(
        hypotheses=(
            Hypothesis(service="a", category=C.APPLICATION, support=0.8, reason="r"),
            Hypothesis(service="b", category=C.DATABASE, support=0.75, reason="r"),
        )
    )
    weak = Assessment(
        hypotheses=(Hypothesis(service="a", category=C.APPLICATION, support=0.5, reason="r"),)
    )
    assert not close.decisive
    assert not weak.decisive
