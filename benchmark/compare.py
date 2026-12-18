"""Compare a benchmark run with the committed baseline; fail on a real drop (IP-20).

python -m benchmark.compare benchmark/results/nightly.json
python -m benchmark.compare benchmark/results/nightly.json --write-baseline

The baseline (``benchmark/baseline.json``) holds, per system, the top-3 accuracy and
evidence precision in percent. A metric that falls more than ``tolerance_points`` below its
baseline fails the comparison. A metric with no baseline yet (``null``) is reported and
never fails, so the first nightly runs only record numbers. When ``GITHUB_STEP_SUMMARY`` is
set, the table is appended to the workflow's step summary.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

BASELINE_PATH = Path(__file__).with_name("baseline.json")
METRICS: dict[str, str] = {
    "top3_accuracy": "Top-3 root-cause accuracy (%)",
    "evidence_precision": "Citation validity (%)",
}


class Baseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = ""
    subset: str = "nightly"
    tolerance_points: float = Field(default=5.0, ge=0)
    systems: dict[str, dict[str, float | None]]


class Row(BaseModel):
    model_config = ConfigDict(frozen=True)

    system: str
    metric: str
    baseline: float | None
    current: float | None
    verdict: str  # ok, regressed, missing, no baseline

    @property
    def failed(self) -> bool:
        return self.verdict in {"regressed", "missing"}


def current_metrics(results: dict[str, Any]) -> dict[str, dict[str, float | None]]:
    """Per system, each compared metric's mean over repeats, in percent."""
    out: dict[str, dict[str, float | None]] = {}
    for summary in results.get("summaries", []):
        values: dict[str, float | None] = {}
        for metric in METRICS:
            mean = summary.get(metric, {}).get("mean")
            values[metric] = None if mean is None else round(100 * float(mean), 2)
        out[str(summary["system"])] = values
    return out


def compare(baseline: Baseline, results: dict[str, Any]) -> list[Row]:
    current = current_metrics(results)
    rows: list[Row] = []
    for system, metrics in baseline.systems.items():
        for metric in METRICS:
            base = metrics.get(metric)
            now = current.get(system, {}).get(metric)
            if base is None:
                verdict = "no baseline"
            elif now is None:
                verdict = "missing"
            elif base - now > baseline.tolerance_points:
                verdict = "regressed"
            else:
                verdict = "ok"
            rows.append(
                Row(system=system, metric=metric, baseline=base, current=now, verdict=verdict)
            )
    return rows


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def render(rows: list[Row], tolerance: float) -> str:
    lines = [
        "| System | Metric | Baseline | This run | Change | Result |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        change = (
            f"{row.current - row.baseline:+.1f}"
            if row.current is not None and row.baseline is not None
            else "n/a"
        )
        lines.append(
            f"| {row.system} | {METRICS[row.metric]} | {_pct(row.baseline)} | "
            f"{_pct(row.current)} | {change} | {row.verdict} |"
        )
    failed = [r for r in rows if r.failed]
    verdict = (
        f"**Failed:** {len(failed)} metric(s) dropped more than {tolerance:g} points"
        " or are missing."
        if failed
        else f"No metric dropped more than {tolerance:g} points."
    )
    return "\n".join(lines) + "\n\n" + verdict + "\n"


def baseline_from(results: dict[str, Any], previous: Baseline) -> Baseline:
    """A new baseline holding this run's numbers for the systems the old one lists."""
    current = current_metrics(results)
    systems = {s: dict(current.get(s, dict.fromkeys(METRICS))) for s in previous.systems}
    return previous.model_copy(update={"systems": systems})


def nightly_errors(results: dict[str, Any]) -> list[str]:
    """Check NFR-2 and coverage even before an empirical baseline exists."""
    from benchmark.bench import read_subset

    expected = set(read_subset("nightly").split(","))
    settings = results.get("settings", {})
    errors = []
    if set(settings.get("scenario_ids", [])) != expected or settings.get("repeats") != 1:
        errors.append("Use the nightly subset and one repeat for this gate.")
    for system in ("multi-agent", "single-agent"):
        completed = [
            s["diagnosis"]["scenario_id"]
            for s in results.get("scores", [])
            if s["diagnosis"]["system"] == system and s["diagnosis"]["status"] == "ok"
        ]
        if set(completed) != expected or len(completed) != len(expected):
            errors.append(f"{system} did not complete the entire nightly subset.")
    summary: dict[str, Any] = next(
        (s for s in results.get("summaries", []) if s["system"] == "multi-agent"), {}
    )
    for metric, floor in (("service_top1_accuracy", 0.70), ("service_top3_accuracy", 0.85)):
        value = summary.get(metric, {}).get("mean")
        if value is None or value < floor:
            errors.append(f"{metric} missing or below {floor:.0%}.")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("results", type=Path, help="a benchmark/results/<name>.json file")
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument(
        "--write-baseline", action="store_true", help="replace the baseline with this run"
    )
    parser.add_argument(
        "--require-nightly", action="store_true", help="Require full coverage and NFR-2"
    )
    args = parser.parse_args(argv)
    results = json.loads(args.results.read_text(encoding="utf-8"))
    baseline = Baseline.model_validate_json(args.baseline.read_text(encoding="utf-8"))
    errors = nightly_errors(results) if args.require_nightly else []
    if args.write_baseline:
        if errors or any(row.current is None for row in compare(baseline, results)):
            print("Incomplete baseline", *errors, file=sys.stderr)
            return 1
        updated = baseline_from(results, baseline)
        args.baseline.write_text(updated.model_dump_json(indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.baseline}")
        return 0
    rows = compare(baseline, results)
    text = "## Benchmark against the baseline\n\n" + render(rows, baseline.tolerance_points)
    if errors:
        text += "\n" + "\n".join(f"- {e}" for e in errors) + "\n"
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    return 1 if errors or any(r.failed for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
