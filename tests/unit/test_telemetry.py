"""Reading telemetry signals out of evidence (ADR-0043)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.telemetry import (
    Coverage,
    SignalKind,
    commit_signals,
    family,
    log_signals,
    metric_signals,
    read,
)

T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)

ERRORS = (
    'sum(rate(http_requests_total{service="payments",status=~"5.."}[1m]))'
    ' / sum(rate(http_requests_total{service="payments"}[1m]))'
)
LATENCY = (
    "histogram_quantile(0.95, sum by (le) "
    '(rate(http_request_duration_seconds_bucket{service="inventory"}[1m])))'
)
DB = (
    "histogram_quantile(0.95, sum by (le) "
    '(rate(db_query_duration_seconds_bucket{service="inventory"}[1m])))'
)
MEMORY = 'process_resident_memory_bytes{service="orders"}'
UP = 'up{service="payments"}'
DEPS = 'sum by (target, reason) (rate(dependency_errors_total{service="orders"}[1m]))'


def metric(
    query: str,
    low: float,
    high: float,
    last: float | None = None,
    labels: str = "{}",
    mean: float | None = None,
) -> Evidence:
    last = high if last is None else last
    mean = (low + high) / 2 if mean is None else mean
    return Evidence(
        id=f"metric:{abs(hash((query, labels, low, high))):x}",
        source="prometheus",
        query=query,
        summary=f"{labels}: last {last:.4g}, min {low:.4g}, max {high:.4g}, mean {mean:.4g} "
        "over 100 points",
        observed_at=T0,
    )


def log(service: str, message: str, level: str = "error", **fields: str) -> Evidence:
    line = json.dumps({"level": level, "service": service, "message": message, **fields})
    return Evidence(
        id=f"log:{abs(hash(line)):x}",
        source="loki",
        query=f'{{service="{service}"}}',
        summary=f"{service}: {line}",
        observed_at=T0,
    )


def commit(service: str, before: timedelta) -> Evidence:
    return Evidence(
        id=f"commit:{service}{before.total_seconds():.0f}",
        source="git",
        query=f"commits to {service} since {(T0 - timedelta(days=7)).isoformat()}",
        summary="abc1234 change (dev, 2026-12-20)",
        observed_at=T0 - before,
    )


def kinds(item: Evidence) -> list[SignalKind]:
    return [s.kind for s in metric_signals(item)[1]]


# ---- metrics: thresholds as partitions -------------------------------------------------------


@pytest.mark.parametrize(
    ("low", "high", "found"),
    [(0.0, 0.3, True), (0.0, 0.05, True), (0.0, 0.049, False), (0.0, 0.01, False)],
)
def test_an_error_ratio_counts_from_five_percent(low: float, high: float, found: bool) -> None:
    assert (kinds(metric(ERRORS, low, high)) == [SignalKind.ERRORS]) is found


@pytest.mark.parametrize(
    ("low", "high", "found"),
    [
        (0.03, 0.93, True),  # 900 ms slower
        (0.03, 0.11, False),  # an 80 ms noise fault stays under the floor
        (0.3, 0.5, False),  # over the floor but not a rise
        (0.0, 0.5, True),  # no low point to compare with: the floor decides
    ],
)
def test_latency_must_cross_a_floor_and_rise(low: float, high: float, found: bool) -> None:
    assert (kinds(metric(LATENCY, low, high)) == [SignalKind.LATENCY]) is found


def test_slow_database_queries_are_their_own_signal() -> None:
    assert kinds(metric(DB, 0.005, 1.5)) == [SignalKind.DB_LATENCY]
    assert kinds(metric(DB, 0.005, 0.03)) == []  # 30 ms queries are not slow


def test_memory_must_grow_by_a_share_and_an_amount() -> None:
    assert kinds(metric(MEMORY, 70e6, 250e6)) == [SignalKind.MEMORY_GROWTH]
    assert kinds(metric(MEMORY, 70e6, 80e6)) == []
    assert kinds(metric(MEMORY, 2e6, 3e6)) == []  # a 1.5x rise of 1 MB is not a leak


def test_a_service_that_stays_down_is_down_but_a_restart_is_not() -> None:
    service, found = metric_signals(metric(UP, 0.0, 1.0, last=0.0))
    assert [s.kind for s in found] == [SignalKind.DOWN]
    assert service is None  # `up` says nothing about the service's own metrics
    assert kinds(metric(UP, 0.0, 1.0, last=1.0, mean=0.97)) == []  # one missed scrape
    assert kinds(metric(UP, 0.0, 1.0, last=1.0, mean=0.5)) == [SignalKind.DOWN]  # mostly down
    assert kinds(metric(UP, 1.0, 1.0)) == []


def test_dependency_errors_name_their_target_and_reason() -> None:
    timeout = metric(DEPS, 0.0, 4.5, labels='{reason="timeout",target="inventory"}')
    error = metric(DEPS, 0.0, 1.2, labels='{reason="error",target="payments"}')
    quiet = metric(DEPS, 0.0, 0.01, labels='{reason="error",target="payments"}')
    [t] = metric_signals(timeout)[1]
    [e] = metric_signals(error)[1]
    assert (t.kind, t.target, t.service) == (SignalKind.DEPENDENCY_TIMEOUT, "inventory", "orders")
    assert (e.kind, e.target) == (SignalKind.DEPENDENCY_ERRORS, "payments")
    assert metric_signals(quiet)[1] == []


def test_a_series_without_a_service_or_numbers_says_nothing() -> None:
    no_service = metric("sum(rate(http_requests_total[1m]))", 0.0, 0.5)
    no_numbers = Evidence(
        id="metric:x",
        source="prometheus",
        query=ERRORS,
        summary="{}: no values",
        observed_at=T0,
    )
    assert metric_signals(no_service) == (None, [])
    assert metric_signals(no_numbers) == (None, [])
    assert kinds(metric('go_goroutines{service="payments"}', 1, 100)) == []


def test_family_names_the_series_a_query_reads() -> None:
    assert [family(q) for q in (ERRORS, LATENCY, DB, MEMORY, DEPS, UP)] == [
        "errors",
        "latency",
        "db_latency",
        "memory",
        "dependency",
        None,
    ]


# ---- logs and commits ------------------------------------------------------------------------


def test_log_lines_show_config_errors_failed_calls_slow_queries_and_crashes() -> None:
    config = log(
        "payments", "unhandled error", error="InvalidConfigError: must be between 0 and 10"
    )
    call = log("orders", "call to inventory failed", target="inventory", reason="timeout")
    call_error = log("orders", "call to payments failed", target="payments", reason="error")
    slow = log("inventory", "slow query", level="warning")
    crash = log("payments", "unhandled error")
    noise = log("orders", "inventory cache stale: connection reset")
    info = log("payments", "request", level="info")
    got = {
        name: [s.kind for s in log_signals(item)[1]]
        for name, item in [
            ("config", config),
            ("call", call),
            ("call_error", call_error),
            ("slow", slow),
            ("crash", crash),
            ("noise", noise),
            ("info", info),
        ]
    }
    assert got == {
        "config": [SignalKind.CONFIG_ERROR],
        "call": [SignalKind.DEPENDENCY_TIMEOUT],
        "call_error": [SignalKind.DEPENDENCY_ERRORS],
        "slow": [SignalKind.DB_LATENCY],
        "crash": [SignalKind.ERRORS],
        "noise": [],
        "info": [],
    }
    assert log_signals(call)[1][0].target == "inventory"


def test_a_log_line_that_is_not_json_is_read_as_plain_text() -> None:
    plain = Evidence(
        id="log:p",
        source="loki",
        query="q",
        summary="payments: call to orders failed",
        observed_at=T0,
    )
    array = Evidence(
        id="log:a", source="loki", query="q", summary="payments: [1, 2]", observed_at=T0
    )
    nameless = Evidence(
        id="log:n", source="loki", query="q", summary="no colon here", observed_at=T0
    )
    assert [s.kind for s in log_signals(plain)[1]] == [SignalKind.DEPENDENCY_ERRORS]
    assert log_signals(array) == ("payments", [])
    assert log_signals(nameless)[1] == []


def test_only_a_commit_shortly_before_the_alert_is_a_recent_change() -> None:
    assert [s.kind for s in commit_signals(commit("payments", timedelta(minutes=5)), T0)] == [
        SignalKind.RECENT_CHANGE
    ]
    assert commit_signals(commit("payments", timedelta(days=3)), T0) == []
    assert commit_signals(commit("payments", -timedelta(minutes=5)), T0) == []  # after it
    diff = Evidence(id="diff:1", source="git", query="diff of abc", summary="+x", observed_at=T0)
    assert commit_signals(diff, T0) == []


# ---- reading a whole store -------------------------------------------------------------------


def test_read_collects_signals_and_what_the_run_could_see() -> None:
    evidence = [
        metric(ERRORS, 0.0, 0.3),
        metric(ERRORS, 0.0, 0.3),  # the same observation twice counts once
        log("orders", "call to payments failed", target="payments", reason="error"),
        commit("payments", timedelta(minutes=3)),
        metric('up{service="inventory"}', 1.0, 1.0),
        Evidence(id="runbook:1", source="runbooks", query="q", summary="s", observed_at=T0),
    ]
    telemetry = read(evidence, T0)
    assert sorted((s.service, s.kind) for s in telemetry.signals) == [
        ("orders", SignalKind.DEPENDENCY_ERRORS),
        ("payments", SignalKind.ERRORS),
        ("payments", SignalKind.RECENT_CHANGE),
    ]
    assert telemetry.coverage == Coverage(
        metrics=frozenset({"payments"}),
        logs=frozenset({"orders"}),
        scraped=frozenset({"payments", "inventory"}),
    )
    assert telemetry.coverage.silent_when_looked_at("inventory")
    assert not telemetry.coverage.silent_when_looked_at("gateway")  # never looked at
    assert telemetry.services() == ("payments", "orders")


def test_a_metric_series_outranks_log_lines_of_the_same_kind() -> None:
    healthy = metric(ERRORS, 0.0, 0.01)
    lines = [log("payments", "unhandled error", route=r) for r in ("/charge", "/refund")]
    assert read([healthy, *lines], T0).signals == ()  # the error ratio says it is noise
    # With the series missing, two error lines stand in; one is not enough.
    assert [s.kind for s in read(lines, T0).signals] == [SignalKind.ERRORS] * 2
    assert read(lines[:1], T0).signals == ()


def test_a_config_error_in_the_logs_counts_even_when_the_metrics_are_there() -> None:
    evidence = [metric(ERRORS, 0.0, 0.9), log("payments", "unhandled error", error="InvalidConfig")]
    assert {s.kind for s in read(evidence, T0).signals} == {
        SignalKind.ERRORS,
        SignalKind.CONFIG_ERROR,
    }
