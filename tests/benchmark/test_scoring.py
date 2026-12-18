"""Scoring a diagnosis against the labelled root cause, and summarising repeats."""

from __future__ import annotations

from decimal import Decimal

import pytest

from benchmark.catalog import Category, RootCause
from benchmark.scoring import (
    Candidate,
    Diagnosis,
    Spread,
    markdown_table,
    percentile,
    score,
    spread,
    summarise,
)

TRUTH = RootCause(
    service="orders",
    category=Category.NETWORK,
    acceptable_services=["inventory"],
    explanation="orders times out calling inventory",
)


def cand(service: str | None, category: str | None = "network") -> Candidate:
    return Candidate(service=service, category=category)


def diag(*candidates: Candidate, **kw: object) -> Diagnosis:
    fields: dict[str, object] = {
        "system": "multi-agent",
        "scenario_id": "s1",
        "repeat": 1,
        "status": "ok",
        "candidates": list(candidates),
        **kw,
    }
    return Diagnosis.model_validate(fields)


def test_top1_needs_service_and_category_to_match() -> None:
    assert score(diag(cand("orders")), TRUTH).top1
    assert score(diag(cand("inventory")), TRUTH).top1  # an accepted service
    assert not score(diag(cand("orders", "database")), TRUTH).top1
    assert not score(diag(cand("payments")), TRUTH).top1
    assert not score(diag(cand(None)), TRUTH).top1
    assert not score(diag(), TRUTH).top1


def test_top3_looks_at_the_first_three_distinct_candidates() -> None:
    repeated = [cand("gateway"), cand("gateway"), cand("payments"), cand("orders")]
    assert score(diag(*repeated), TRUTH).top3  # duplicates do not use up a place
    four = [cand("gateway"), cand("payments"), cand("orders", "config"), cand("orders")]
    result = score(diag(*four), TRUTH)
    assert not result.top1
    assert not result.top3


def test_evidence_precision_is_supported_over_cited() -> None:
    assert score(diag(cited_evidence=4, supported_evidence=3), TRUTH).evidence_precision == 0.75
    assert score(diag(), TRUTH).evidence_precision is None


def test_percentile_is_nearest_rank() -> None:
    assert percentile([], 95) is None
    assert percentile([3.0], 95) == 3.0
    assert percentile([float(i) for i in range(1, 21)], 95) == 19.0
    assert percentile([5.0, 1.0, 3.0], 50) == 3.0


def test_spread_over_repeats() -> None:
    assert spread([]) == Spread(mean=None, stdev=None)
    assert spread([None, 0.5]) == Spread(mean=0.5, stdev=0.0)
    two = spread([0.4, 0.6])
    assert two.mean == pytest.approx(0.5)
    assert two.stdev == pytest.approx(0.1414, abs=1e-3)
    assert two.show("{:.1f}", 100) == "50.0 ± 14.1"
    assert Spread(mean=None, stdev=None).show() == "n/a"
    assert Spread(mean=2.0, stdev=0.0).show() == "2.0"


def test_summary_counts_failures_as_wrong_and_times_only_finished_runs() -> None:
    scores = [
        score(diag(cand("orders"), scenario_id="a", seconds=10, tokens=100), TRUTH),
        score(diag(cand("gateway"), scenario_id="b", seconds=30, tokens=300), TRUTH),
        score(diag(scenario_id="c", status="timeout", seconds=600, tokens=9), TRUTH),
        score(
            diag(cand("orders"), scenario_id="a", repeat=2, seconds=20, cost_usd=Decimal("0.02")),
            TRUTH,
        ),
        score(diag(cand("orders"), system="single-agent", scenario_id="a", seconds=5), TRUTH),
    ]

    multi, single = summarise(scores)

    assert multi.system == "multi-agent"
    assert single.system == "single-agent"
    first = multi.repeats[0]
    assert (first.scenarios, first.completed) == (3, 2)
    assert first.top1_accuracy == pytest.approx(1 / 3)
    assert first.median_s == 20.0  # the timed-out run is not timed
    assert first.tokens_per_incident == 200.0
    assert multi.repeats[1].top1_accuracy == 1.0
    assert multi.top1_accuracy.mean == pytest.approx((1 / 3 + 1) / 2)
    assert multi.cost_per_incident_usd.mean == pytest.approx(0.01)
    assert single.top3_accuracy.mean == 1.0


def test_a_finished_diagnosis_naming_no_cause_abstains() -> None:
    abstained = score(diag(), TRUTH)
    assert abstained.abstained
    assert not abstained.top1
    assert not abstained.top3


def test_a_failed_diagnosis_or_one_naming_a_cause_does_not_abstain() -> None:
    assert not score(diag(status="failed"), TRUTH).abstained
    assert not score(diag(cand("gateway")), TRUTH).abstained


def test_the_abstention_rate_is_over_every_scenario() -> None:
    scores = [
        score(diag(scenario_id="a"), TRUTH),
        score(diag(cand("orders"), scenario_id="b"), TRUTH),
        score(diag(scenario_id="c", status="failed"), TRUTH),
        score(diag(cand("orders"), scenario_id="d"), TRUTH),
    ]
    (summary,) = summarise(scores)
    assert summary.abstention_rate.mean == pytest.approx(1 / 4)
    assert "| No root cause named (%) | 25.0 |" in markdown_table([summary])


def test_markdown_table_has_a_row_per_metric_and_a_column_per_system() -> None:
    scores = [
        score(diag(cand("orders"), seconds=12), TRUTH),
        score(diag(cand("gateway"), system="single-agent", seconds=4), TRUTH),
    ]

    table = markdown_table(summarise(scores))

    lines = table.splitlines()
    assert lines[0] == "| Metric | multi-agent | single-agent |"
    assert "| Top-1 root-cause accuracy (%) | 100.0 | 0.0 |" in lines
    assert "| Citation validity (%) | n/a | n/a |" in lines
    assert "| Median time to diagnosis (s) | 12.0 | 4.0 |" in lines
    assert "1 repeat(s)" in table


NO_CAUSE = TRUTH.model_copy(update={"expect_no_cause": True})


def test_where_no_cause_can_be_known_naming_none_is_right() -> None:
    right = score(diag(), NO_CAUSE)
    assert (right.top1, right.top3, right.abstained) == (True, True, True)


def test_where_no_cause_can_be_known_naming_any_cause_is_wrong() -> None:
    guessed = score(diag(cand("orders")), NO_CAUSE)
    assert (guessed.top1, guessed.top3) == (False, False)
    assert guessed.service_top1  # the service it named is still the injected one


def test_a_failed_diagnosis_is_never_a_right_abstention() -> None:
    failed = score(diag(status="failed"), NO_CAUSE)
    assert (failed.top1, failed.abstained) == (False, False)
