"""Nightly regression check against benchmark/baseline.json (IP-20)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from benchmark.compare import BASELINE_PATH, Baseline, compare, main, render


def results(
    top3: float | None, precision: float | None, system: str = "multi-agent"
) -> dict[str, Any]:
    return {
        "summaries": [
            {
                "system": system,
                "top3_accuracy": {"mean": top3, "stdev": 0.0},
                "evidence_precision": {"mean": precision, "stdev": None},
            }
        ]
    }


def baseline(top3: float | None = 80.0, precision: float | None = 90.0) -> Baseline:
    return Baseline(
        systems={"multi-agent": {"top3_accuracy": top3, "evidence_precision": precision}}
    )


def test_the_committed_baseline_loads_and_has_no_numbers_yet() -> None:
    committed = Baseline.model_validate_json(BASELINE_PATH.read_text(encoding="utf-8"))
    assert committed.tolerance_points == 5.0
    assert set(committed.systems) == {"multi-agent", "single-agent"}


def test_a_drop_within_five_points_passes_and_beyond_fails() -> None:
    rows = compare(baseline(), results(0.76, 0.84))
    assert [r.verdict for r in rows] == ["ok", "regressed"]
    assert rows[0].current == 76.0
    assert rows[1].failed


def test_exactly_five_points_down_still_passes() -> None:
    assert [r.verdict for r in compare(baseline(), results(0.75, 0.85))] == ["ok", "ok"]


def test_no_baseline_never_fails_and_a_missing_metric_does() -> None:
    assert [r.verdict for r in compare(baseline(None, None), results(0.1, 0.1))] == [
        "no baseline",
        "no baseline",
    ]
    rows = compare(baseline(), results(None, 0.95))
    assert [r.verdict for r in rows] == ["missing", "ok"]
    rows = compare(baseline(), results(0.9, 0.9, system="single-agent"))
    assert all(r.verdict == "missing" for r in rows)


def test_render_shows_change_and_verdict() -> None:
    text = render(compare(baseline(), results(0.70, 0.95)), 5.0)
    assert (
        "| multi-agent | Top-3 root-cause accuracy (%) | 80.0 | 70.0 | -10.0 | regressed |" in text
    )
    assert "**Failed:** 1 metric(s)" in text
    ok = render(compare(baseline(None), results(0.70, 0.95)), 5.0)
    assert "| n/a | no baseline |" in ok
    assert "No metric dropped" in ok


def _files(tmp_path: Path, base: Baseline, run: dict[str, Any]) -> tuple[Path, Path]:
    base_path = tmp_path / "baseline.json"
    base_path.write_text(base.model_dump_json(), encoding="utf-8")
    run_path = tmp_path / "run.json"
    run_path.write_text(json.dumps(run), encoding="utf-8")
    return base_path, run_path


def test_cli_exit_code_and_step_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    base_path, run_path = _files(tmp_path, baseline(), results(0.5, 0.9))

    assert main([str(run_path), "--baseline", str(base_path)]) == 1
    assert "regressed" in summary.read_text()

    good = tmp_path / "good.json"
    good.write_text(json.dumps(results(0.85, 0.9)), encoding="utf-8")
    assert main([str(good), "--baseline", str(base_path)]) == 0


def test_write_baseline_takes_this_runs_numbers(tmp_path: Path) -> None:
    base_path, run_path = _files(tmp_path, baseline(None, None), results(0.8123, 0.9))

    assert main([str(run_path), "--baseline", str(base_path), "--write-baseline"]) == 0

    written = Baseline.model_validate_json(base_path.read_text())
    assert written.systems["multi-agent"] == {"top3_accuracy": 81.23, "evidence_precision": 90.0}
