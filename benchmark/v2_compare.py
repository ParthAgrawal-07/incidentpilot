"""v1 against v2 (IP-24): the before/after table that every optimization is measured with.

``make bench-compare`` scores ``core`` (v1, no optimization) and ``core-v2`` (every optimization
this build knows, ADR-0031) on the same 15 nightly scenarios, then runs this module on the
results file:

    python -m benchmark.v2_compare benchmark/results/compare-2027-01-25.json

It prints one row per metric with v1, v2 and the change, writes the same table next to the
results as ``<name>-v1-vs-v2.md``, and says whether v2 kept top-3 accuracy within one point of
v1 (the sprint's bar). It exits 1 when either system is missing from the results.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from benchmark.ablations import CORE, CORE_V2

ACCURACY_TOLERANCE_POINTS = 1.0
"""v2 may lose at most this many points of top-3 accuracy against v1."""


class Metric(BaseModel):
    """One row: where to read it in a summary and how to show it."""

    model_config = ConfigDict(frozen=True)

    label: str
    key: str
    kind: str  # "pct": a 0..1 share shown in %, change in points; "num": change in %
    fmt: str = "{:.1f}"


METRICS: tuple[Metric, ...] = (
    Metric(label="Median time to diagnosis (s)", key="median_s", kind="num"),
    Metric(label="p95 time to diagnosis (s)", key="p95_s", kind="num"),
    Metric(label="Tokens per incident", key="tokens_per_incident", kind="num", fmt="{:,.0f}"),
    Metric(label="Cost per incident (USD)", key="cost_per_incident_usd", kind="num", fmt="{:.4f}"),
    Metric(label="Top-1 root-cause accuracy (%)", key="top1_accuracy", kind="pct"),
    Metric(label="Top-3 root-cause accuracy (%)", key="top3_accuracy", kind="pct"),
    Metric(label="Citation validity (%)", key="evidence_precision", kind="pct"),
)


class Row(BaseModel):
    model_config = ConfigDict(frozen=True)

    metric: Metric
    v1: float | None
    v2: float | None

    def change(self) -> str:
        if self.v1 is None or self.v2 is None:
            return "n/a"
        if self.metric.kind == "pct":
            return f"{(self.v2 - self.v1) * 100:+.1f} pts"
        if self.v1 == 0:
            return "n/a"
        return f"{(self.v2 - self.v1) / self.v1 * 100:+.1f}%"

    def show(self, value: float | None) -> str:
        if value is None:
            return "n/a"
        scale = 100.0 if self.metric.kind == "pct" else 1.0
        return self.metric.fmt.format(value * scale)


class MissingSystemError(KeyError):
    """The results file has no summary for v1 or v2."""


def _means(results: dict[str, Any], system: str) -> dict[str, float | None]:
    for summary in results.get("summaries", []):
        if summary.get("system") == system:
            return {m.key: summary.get(m.key, {}).get("mean") for m in METRICS}
    raise MissingSystemError(system)


def compare(results: dict[str, Any]) -> list[Row]:
    """v1 (``core``) against v2 (``core-v2``), one row per metric."""
    v1, v2 = _means(results, CORE), _means(results, CORE_V2)
    return [Row(metric=m, v1=v1[m.key], v2=v2[m.key]) for m in METRICS]


def accuracy_kept(rows: list[Row]) -> bool | None:
    """Whether v2's top-3 accuracy is within the tolerance of v1's (None if unmeasured)."""
    top3 = next(r for r in rows if r.metric.key == "top3_accuracy")
    if top3.v1 is None or top3.v2 is None:
        return None
    return (top3.v1 - top3.v2) * 100 <= ACCURACY_TOLERANCE_POINTS


def render(name: str, rows: list[Row], results: dict[str, Any]) -> str:
    settings = results.get("settings", {})
    lines = [
        f"# v1 vs v2: {name}",
        "",
        "| Metric | v1 (`core`) | v2 (`core-v2`) | Change |",
        "| --- | ---: | ---: | ---: |",
    ]
    lines += [
        f"| {r.metric.label} | {r.show(r.v1)} | {r.show(r.v2)} | {r.change()} |" for r in rows
    ]
    kept = accuracy_kept(rows)
    verdict = {
        True: "v2 keeps top-3 accuracy within 1 point of v1.",
        False: "v2 loses more than 1 point of top-3 accuracy against v1.",
        None: "Top-3 accuracy was not measured for both systems.",
    }[kept]
    lines += [
        "",
        f"{settings.get('scenarios', '?')} scenarios, {settings.get('repeats', '?')} repeat(s) "
        "each, temperature 0. Means over repeats; changes in % of v1, accuracy changes in "
        "percentage points.",
        "",
        verdict,
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", type=Path, help="a results JSON written by benchmark.bench")
    args = parser.parse_args(argv)
    try:
        results = json.loads(args.results.read_text(encoding="utf-8"))
        rows = compare(results)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    except MissingSystemError as exc:
        print(
            f"no {exc.args[0]!r} system in {args.results}; run make bench-compare", file=sys.stderr
        )
        return 1
    name = str(results.get("name", args.results.stem))
    text = render(name, rows, results)
    out = args.results.with_name(f"{args.results.stem}-v1-vs-v2.md")
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"table: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
