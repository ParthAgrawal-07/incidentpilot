"""Scoring diagnoses against the ground truth, and summarising repeats (IP-19, ADR-0021).

Everything here is pure: a ``Diagnosis`` is what one system said about one scenario in one
repeat; ``score`` compares it with the labelled root cause; ``summarise`` turns all scored
diagnoses into one row per system with the mean and spread over repeats.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from benchmark.catalog import RootCause

DiagnosisStatus = Literal["ok", "failed", "timeout", "error"]


class Candidate(BaseModel):
    """One ranked root-cause candidate: a service and a category."""

    model_config = ConfigDict(frozen=True)

    service: str | None
    category: str | None
    confidence: float = 0.0
    claim: str = ""


class Diagnosis(BaseModel):
    """What one system concluded about one scenario in one repeat, and what it cost."""

    model_config = ConfigDict(frozen=True)

    system: str
    scenario_id: str
    repeat: int = Field(ge=1)
    status: DiagnosisStatus
    candidates: list[Candidate] = Field(default_factory=list)
    """Most likely first."""
    cited_evidence: int = Field(default=0, ge=0)
    supported_evidence: int = Field(default=0, ge=0)
    seconds: float = Field(default=0.0, ge=0)
    tokens: int = Field(default=0, ge=0)
    cost_usd: Decimal = Field(default=Decimal(0), ge=0)
    run_id: str | None = None
    error: str | None = None


class Score(BaseModel):
    """A diagnosis compared with the ground truth."""

    model_config = ConfigDict(frozen=True)

    diagnosis: Diagnosis
    service_top1: bool
    service_top3: bool
    top1: bool
    top3: bool
    abstained: bool
    """Finished but named no root cause (an "insufficient evidence" report). Counted apart
    from failures. Right only where the ground truth expects no cause (``expect_no_cause``)."""
    evidence_precision: float | None


def matches(candidate: Candidate, truth: RootCause) -> bool:
    """Right when both the service (or an accepted one) and the category match."""
    return (
        candidate.service is not None
        and truth.accepts(candidate.service)
        and candidate.category == truth.category.value
    )


def distinct(candidates: Sequence[Candidate]) -> list[Candidate]:
    """Candidates with repeated (service, category) pairs removed, order kept."""
    seen: set[tuple[str | None, str | None]] = set()
    out: list[Candidate] = []
    for candidate in candidates:
        key = (candidate.service, candidate.category)
        if key not in seen:
            seen.add(key)
            out.append(candidate)
    return out


def score(diagnosis: Diagnosis, truth: RootCause) -> Score:
    ranked = distinct(diagnosis.candidates) if diagnosis.status == "ok" else []
    precision = (
        diagnosis.supported_evidence / diagnosis.cited_evidence
        if diagnosis.cited_evidence
        else None
    )
    services = list(dict.fromkeys(c.service for c in ranked if c.service))
    abstained = diagnosis.status == "ok" and not ranked
    if truth.expect_no_cause:
        # Naming no cause is the right answer here, and naming any cause is wrong.
        top1 = top3 = abstained
    else:
        top1 = bool(ranked) and matches(ranked[0], truth)
        top3 = any(matches(c, truth) for c in ranked[:3])
    return Score(
        diagnosis=diagnosis,
        service_top1=bool(services) and truth.accepts(services[0]),
        service_top3=any(truth.accepts(service) for service in services[:3]),
        top1=top1,
        top3=top3,
        abstained=abstained,
        evidence_precision=precision,
    )


class Spread(BaseModel):
    """Mean and standard deviation of one metric over the repeats (None if never measured)."""

    model_config = ConfigDict(frozen=True)

    mean: float | None
    stdev: float | None

    def show(self, fmt: str = "{:.1f}", scale: float = 1.0) -> str:
        if self.mean is None:
            return "n/a"
        text = fmt.format(self.mean * scale)
        if self.stdev:
            text += " ± " + fmt.format(self.stdev * scale)
        return text


class RepeatMetrics(BaseModel):
    """One system's metrics over every scenario of one repeat."""

    model_config = ConfigDict(frozen=True)

    repeat: int
    scenarios: int
    completed: int
    service_top1_accuracy: float
    service_top3_accuracy: float
    top1_accuracy: float
    top3_accuracy: float
    abstention_rate: float
    evidence_precision: float | None
    median_s: float | None
    p95_s: float | None
    tokens_per_incident: float | None
    cost_per_incident_usd: float | None


class SystemSummary(BaseModel):
    """One system's metrics, each as mean and spread over the repeats."""

    model_config = ConfigDict(frozen=True)

    system: str
    repeats: list[RepeatMetrics]
    service_top1_accuracy: Spread
    service_top3_accuracy: Spread
    top1_accuracy: Spread
    top3_accuracy: Spread
    abstention_rate: Spread
    evidence_precision: Spread
    median_s: Spread
    p95_s: Spread
    tokens_per_incident: Spread
    cost_per_incident_usd: Spread


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100); None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def _mean(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return statistics.fmean(present) if present else None


def spread(values: Iterable[float | None]) -> Spread:
    present = [v for v in values if v is not None]
    if not present:
        return Spread(mean=None, stdev=None)
    stdev = statistics.stdev(present) if len(present) > 1 else 0.0
    return Spread(mean=statistics.fmean(present), stdev=stdev)


def repeat_metrics(repeat: int, scores: Sequence[Score]) -> RepeatMetrics:
    """Metrics of one system over one repeat. A failed diagnosis counts as wrong."""
    total = len(scores)
    done = [s for s in scores if s.diagnosis.status == "ok"]
    times = [s.diagnosis.seconds for s in done]
    return RepeatMetrics(
        repeat=repeat,
        scenarios=total,
        completed=len(done),
        service_top1_accuracy=sum(s.service_top1 for s in scores) / total if total else 0.0,
        service_top3_accuracy=sum(s.service_top3 for s in scores) / total if total else 0.0,
        top1_accuracy=sum(s.top1 for s in scores) / total if total else 0.0,
        top3_accuracy=sum(s.top3 for s in scores) / total if total else 0.0,
        abstention_rate=sum(s.abstained for s in scores) / total if total else 0.0,
        evidence_precision=_mean(s.evidence_precision for s in done),
        median_s=statistics.median(times) if times else None,
        p95_s=percentile(times, 95),
        tokens_per_incident=_mean(float(s.diagnosis.tokens) for s in done),
        cost_per_incident_usd=_mean(float(s.diagnosis.cost_usd) for s in done),
    )


def summarise(scores: Iterable[Score]) -> list[SystemSummary]:
    """One summary per system, in the order systems first appear."""
    by_system: dict[str, dict[int, list[Score]]] = defaultdict(lambda: defaultdict(list))
    for item in scores:
        by_system[item.diagnosis.system][item.diagnosis.repeat].append(item)
    summaries: list[SystemSummary] = []
    for system, repeats in by_system.items():
        rows = [repeat_metrics(r, repeats[r]) for r in sorted(repeats)]
        summaries.append(
            SystemSummary(
                system=system,
                repeats=rows,
                service_top1_accuracy=spread(r.service_top1_accuracy for r in rows),
                service_top3_accuracy=spread(r.service_top3_accuracy for r in rows),
                top1_accuracy=spread(r.top1_accuracy for r in rows),
                top3_accuracy=spread(r.top3_accuracy for r in rows),
                abstention_rate=spread(r.abstention_rate for r in rows),
                evidence_precision=spread(r.evidence_precision for r in rows),
                median_s=spread(r.median_s for r in rows),
                p95_s=spread(r.p95_s for r in rows),
                tokens_per_incident=spread(r.tokens_per_incident for r in rows),
                cost_per_incident_usd=spread(r.cost_per_incident_usd for r in rows),
            )
        )
    return summaries


ROWS: tuple[tuple[str, str, str, float], ...] = (
    ("Top-1 service accuracy (%)", "service_top1_accuracy", "{:.1f}", 100.0),
    ("Top-3 service accuracy (%)", "service_top3_accuracy", "{:.1f}", 100.0),
    ("Top-1 root-cause accuracy (%)", "top1_accuracy", "{:.1f}", 100.0),
    ("Top-3 root-cause accuracy (%)", "top3_accuracy", "{:.1f}", 100.0),
    ("No root cause named (%)", "abstention_rate", "{:.1f}", 100.0),
    ("Citation validity (%)", "evidence_precision", "{:.1f}", 100.0),
    ("Median time to diagnosis (s)", "median_s", "{:.1f}", 1.0),
    ("p95 time to diagnosis (s)", "p95_s", "{:.1f}", 1.0),
    ("Tokens per incident", "tokens_per_incident", "{:,.0f}", 1.0),
    ("Cost per incident (USD)", "cost_per_incident_usd", "{:.4f}", 1.0),
)


def markdown_table(summaries: Sequence[SystemSummary]) -> str:
    """Metrics down, systems across; each cell is mean ± standard deviation over repeats."""
    header = "| Metric | " + " | ".join(s.system for s in summaries) + " |"
    rule = "| --- |" + " --- |" * len(summaries)
    lines = [header, rule]
    for label, attr, fmt, scale in ROWS:
        cells = [getattr(s, attr).show(fmt, scale) for s in summaries]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    runs = [f"{s.system}: {len(s.repeats)} repeat(s)" for s in summaries]
    return (
        "\n".join(lines) + "\n\nMean ± standard deviation over repeats (" + "; ".join(runs) + ").\n"
    )
