"""The v1 vs v2 table (IP-24): core against core-v2 from one results file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from benchmark.v2_compare import accuracy_kept, compare, main, render


def summary(system: str, **means: float | None) -> dict[str, Any]:
    keys = (
        "median_s",
        "p95_s",
        "tokens_per_incident",
        "cost_per_incident_usd",
        "top1_accuracy",
        "top3_accuracy",
        "evidence_precision",
    )
    return {"system": system, **{k: {"mean": means.get(k), "stdev": 0.0} for k in keys}}


def results(v1_top3: float = 0.6, v2_top3: float = 0.6) -> dict[str, Any]:
    return {
        "name": "compare-test",
        "settings": {"scenarios": 15, "repeats": 1},
        "summaries": [
            summary(
                "core",
                median_s=40.0,
                p95_s=80.0,
                tokens_per_incident=20000,
                cost_per_incident_usd=0.02,
                top3_accuracy=v1_top3,
                evidence_precision=0.9,
            ),
            summary(
                "core-v2",
                median_s=30.0,
                p95_s=60.0,
                tokens_per_incident=12000,
                cost_per_incident_usd=0.012,
                top3_accuracy=v2_top3,
                evidence_precision=None,
            ),
        ],
    }


def test_changes_are_relative_for_cost_and_in_points_for_accuracy() -> None:
    rows = {r.metric.key: r for r in compare(results(0.6, 0.667))}
    assert rows["median_s"].change() == "-25.0%"
    assert rows["tokens_per_incident"].change() == "-40.0%"
    assert rows["top3_accuracy"].change() == "+6.7 pts"
    assert rows["evidence_precision"].change() == "n/a"
    assert rows["top3_accuracy"].show(0.6) == "60.0"
    assert rows["tokens_per_incident"].show(12000) == "12,000"


@pytest.mark.parametrize(
    ("v1", "v2", "kept"), [(0.6, 0.6, True), (0.6, 0.595, True), (0.6, 0.58, False)]
)
def test_v2_may_lose_at_most_one_point_of_top3_accuracy(v1: float, v2: float, kept: bool) -> None:
    assert accuracy_kept(compare(results(v1, v2))) is kept


def test_unmeasured_accuracy_is_neither_kept_nor_lost() -> None:
    data = results()
    data["summaries"][1]["top3_accuracy"]["mean"] = None
    rows = compare(data)
    assert accuracy_kept(rows) is None
    assert "not measured" in render("x", rows, data)


def test_zero_v1_has_no_relative_change() -> None:
    data = results()
    data["summaries"][0]["median_s"]["mean"] = 0.0
    assert compare(data)[0].change() == "n/a"


def test_main_writes_the_table_next_to_the_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "compare-test.json"
    path.write_text(json.dumps(results()), encoding="utf-8")
    assert main([str(path)]) == 0
    table = (tmp_path / "compare-test-v1-vs-v2.md").read_text(encoding="utf-8")
    assert "| Median time to diagnosis (s) | 40.0 | 30.0 | -25.0% |" in table
    assert "within 1 point" in table
    assert "v1-vs-v2.md" in capsys.readouterr().out


def test_main_says_which_system_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = results()
    data["summaries"] = data["summaries"][:1]
    path = tmp_path / "only-v1.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main([str(path)]) == 1
    assert "'core-v2'" in capsys.readouterr().err


def test_main_rejects_an_unreadable_file(tmp_path: Path) -> None:
    assert main([str(tmp_path / "missing.json")]) == 2
