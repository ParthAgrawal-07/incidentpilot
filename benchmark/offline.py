"""Offline benchmark: every scenario, no stack and no model (``make bench-offline``, ADR-0043).

``make bench`` is the real test: it breaks the demo, waits for the alert and lets the live model
investigate. It needs the stack, a Groq key and an hour or more. This harness answers a narrower
question in a few seconds, on all 79 scenarios: given the telemetry a run would collect, how well
does the deterministic part of the diagnosis (reading signals, telling causes from symptoms,
ranking, calibrating, abstaining) do?

For each scenario and repeat it *simulates* the evidence the investigators would gather: the six
metric series the metrics agent asks for, the error lines the logs agent finds and the commits
the code agent lists, for the alerting service and every service it calls. The simulation
follows the demo's own behaviour (``demo/common``): an error in payments makes orders' calls to
payments fail with 502 and orders' own error ratio rise, a slow query raises the service's
database p95 and the latency of everything that waits on it, a stopped service leaves only
``up == 0``, quiet logs and quiet metrics leave nothing. Each series gets +-15% jitter and is
lost with probability 0.1, as a failed scrape or query would be.

Systems scored:

* ``alert-only``: the existing fixed rule (``AlertOnlyDiagnoser``): the alerting service with its
  alert's usual categories.
* ``telemetry``: the new causal engine on its own (``domain.causal``): no model at all.
* ``replay-before`` and ``replay-after``: the report the critic writes, from the same synthetic
  investigator findings, with the telemetry switched off (the ranking as it was) and on. The
  findings come from a stated noise model of a model-driven investigator (``SyntheticInvestigator``)
  that names the right service more often than the right kind of fault and often calls a
  symptom the cause, which is what the first live runs showed. It is an assumption, so read the
  replay rows as "how much the telemetry corrects a noisy investigator", not as live accuracy.

This is a simulation written alongside the engine it scores. It shows the logic is right on the
behaviours it models; only ``make bench`` shows how the product does on the real demo.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from benchmark.catalog import (
    BENCHMARK_PATH,
    CodeChangeStep,
    FaultStep,
    Scenario,
    StopServiceStep,
    load_catalog,
)
from benchmark.scoring import Candidate, Diagnosis, Score, score
from incidentpilot.domain.causal import assess, insufficient
from incidentpilot.domain.findings import CausalRole, Evidence, Finding, RootCauseCategory
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import build_report
from incidentpilot.domain.telemetry import read

ROOT = Path(__file__).resolve().parents[1]
SERVICES_PATH = ROOT / "config" / "services.yaml"
RESULTS = Path(__file__).parent / "results"

T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
"""When every simulated alert fires."""
WINDOW_START = T0 - timedelta(minutes=15)
NOW = T0 + timedelta(minutes=1)
RPS = 5.0
BASE_LATENCY_S = 0.03
BASE_DB_S = 0.005
BASE_MEMORY = 70e6
TIMEOUT_S = 2.0
JITTER = 0.15
DROP = 0.1
"""Chance that one metric series or one service's logs are missing from the run."""

ALERT_CATEGORIES: dict[str, tuple[str, ...]] = {
    "HighErrorRate": ("application", "config", "network"),
    "HighLatency": ("application", "database", "code_change"),
    "MemoryGrowth": ("resource",),
    "ServiceDown": ("availability",),
}
"""The alert-only rule's categories (``benchmark.diagnosers.AlertOnlyDiagnoser``)."""


def dependencies(path: Path = SERVICES_PATH) -> dict[str, tuple[str, ...]]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    return {name: tuple(info.get("depends_on", ())) for name, info in raw.items()}


def reachable(deps: dict[str, tuple[str, ...]], service: str) -> list[str]:
    """The service and every service it calls, directly or not, as the planner investigates."""
    seen, todo = [service], list(deps.get(service, ()))
    while todo:
        name = todo.pop(0)
        if name not in seen:
            seen.append(name)
            todo += deps.get(name, ())
    return seen


@dataclass
class State:
    """What is wrong inside one service, before its callers feel it."""

    errors: float = 0.0
    latency_s: float = 0.0
    db_s: float = 0.0
    leak_mb: float = 0.0
    down: bool = False
    config_message: str | None = None
    timeout_target: str | None = None
    commit: str | None = None
    quiet_logs: bool = False
    quiet_metrics: bool = False
    noise_message: str | None = None


def _number(params: dict[str, float | str], key: str, default: float) -> float:
    value = params.get(key, default)
    return float(value) if isinstance(value, int | float) else default


def faulted(scenario: Scenario, services: Iterable[str]) -> dict[str, State]:
    """Each service's own state while the scenario's faults are active."""
    states = {name: State() for name in services}
    for step in scenario.injection:
        state = states[step.service]
        if isinstance(step, StopServiceStep):
            state.down = True
        elif isinstance(step, CodeChangeStep):
            state.commit = step.commit_message
            if "fee-fraction" in step.patch:
                state.errors = 1.0
                state.config_message = (
                    "InvalidConfigError: fee_percent must be between 0 and 1, got 2.5"
                )
            elif "warehouse" in step.patch:
                state.latency_s += 0.6
        elif isinstance(step, FaultStep):
            _apply(state, step)
    return states


def _apply(state: State, step: FaultStep) -> None:
    kind, params = step.type.value, step.params
    if kind == "error_rate":
        state.errors = min(1.0, state.errors + _number(params, "rate", 0.5))
    elif kind == "latency":
        state.latency_s += _number(params, "ms", 800.0) / 1000
    elif kind == "slow_query":
        state.db_s = _number(params, "ms", 1500.0) / 1000
        state.latency_s += state.db_s
    elif kind == "memory_leak":
        state.leak_mb = _number(params, "mb_per_request", 1.0)
    elif kind == "bad_config":
        key, value = str(params.get("key", "fee_percent")), str(params.get("value", "-5"))
        state.errors = 1.0
        state.config_message = (
            f"InvalidConfigError: {key} must be between 0 and 10, got {value}"
            if key == "fee_percent"
            else f"ValueError: could not convert string to float: '{value}'"
        )
    elif kind == "dependency_timeout":
        state.timeout_target = str(params.get("target", "*"))
    elif kind == "quiet_logs":
        state.quiet_logs = True
    elif kind == "quiet_metrics":
        state.quiet_metrics = True
    elif kind == "log_noise":
        state.noise_message = str(params.get("message", "cache refresh failed: connection reset"))


@dataclass
class Seen:
    """How a service looks from the outside once its own fault and its dependencies' add up."""

    errors: float
    latency_s: float
    calls: dict[tuple[str, str], float] = field(default_factory=dict)
    """(target, reason) -> failed calls per second."""


def observe(states: dict[str, State], deps: dict[str, tuple[str, ...]]) -> dict[str, Seen]:
    seen: dict[str, Seen] = {}

    def visit(name: str) -> Seen:
        if name in seen:
            return seen[name]
        state = states[name]
        ok = 1.0 - state.errors
        latency = BASE_LATENCY_S + state.latency_s
        calls: dict[tuple[str, str], float] = {}
        for target in deps.get(name, ()):
            below = visit(target)
            timed_out = state.timeout_target in {target, "*"} or below.latency_s >= TIMEOUT_S
            if timed_out:
                failure, reason, latency = 1.0, "timeout", latency + TIMEOUT_S
            elif states[target].down:
                failure, reason = 1.0, "error"
            else:
                failure, reason = below.errors, "error"
                latency += below.latency_s
            if failure > 0:
                calls[(target, reason)] = RPS * ok * failure
            ok *= 1.0 - failure
        result = Seen(errors=1.0 - ok, latency_s=latency, calls=calls)
        seen[name] = result
        return result

    for name in states:
        visit(name)
    return seen


class Collector:
    """Builds the Evidence items the investigators would collect, seeded per scenario."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.items: list[Evidence] = []
        self.by_service: dict[str, list[Evidence]] = {}

    def _id(self, *parts: object) -> str:
        return hashlib.sha256(repr(parts).encode()).hexdigest()[:16]

    def _j(self, value: float) -> float:
        return value * (1 + self.rng.uniform(-JITTER, JITTER))

    def _add(self, service: str, item: Evidence) -> None:
        self.items.append(item)
        self.by_service.setdefault(service, []).append(item)

    def series(
        self, service: str, promql: str, before: float, after: float, labels: str = "{}"
    ) -> None:
        if self.rng.random() < DROP:
            return
        low, high = sorted((self._j(before), self._j(after)))
        mean = (2 * self._j(before) + self._j(after)) / 3
        summary = (
            f"{labels}: last {self._j(after):.4g}, min {low:.4g}, max {high:.4g}, "
            f"mean {mean:.4g} over 100 points"
        )
        self._add(
            service,
            Evidence(
                id=f"metric:{self._id(promql, labels)}",
                source="prometheus",
                query=promql,
                summary=summary,
                observed_at=NOW,
            ),
        )

    def log(self, service: str, level: str, message: str, **fields: str) -> None:
        line = json.dumps({"level": level, "service": service, "message": message, **fields})
        self._add(
            service,
            Evidence(
                id=f"log:{self._id(service, line, len(self.items))}",
                source="loki",
                query=f'{{service="{service}"}}',
                summary=f"{service}: {line}",
                observed_at=T0 - timedelta(seconds=self.rng.uniform(1, 60)),
            ),
        )

    def commit(self, service: str, subject: str, at: datetime) -> None:
        self._add(
            service,
            Evidence(
                id=f"commit:{self._id(service, subject, at)}",
                source="git",
                query=f"commits to {service} since {(T0 - timedelta(days=7)).isoformat()}",
                summary=f"{self._id(subject)[:7]} {subject} (dev, {at.date().isoformat()})",
                observed_at=at,
            ),
        )


def collect(
    scenario: Scenario, deps: dict[str, tuple[str, ...]], rng: random.Random
) -> tuple[list[Evidence], dict[str, list[Evidence]]]:
    """What a run investigating this scenario's alert would see."""
    services = reachable(deps, scenario.expected_alert.service)
    states = faulted(scenario, deps)
    seen = observe(states, deps)
    out = Collector(rng)
    for name in services:
        _metrics(out, name, states[name], seen[name])
        _logs(out, name, states[name], seen[name])
        out.commit(name, f"chore({name}): tidy handler", T0 - timedelta(days=rng.randint(2, 6)))
        if states[name].commit:
            out.commit(name, states[name].commit or "", T0 - timedelta(minutes=rng.randint(2, 9)))
    return out.items, out.by_service


def _q(template: str, service: str) -> str:
    return template.replace("SERVICE", f'service="{service}"')


def _metrics(out: Collector, name: str, state: State, seen: Seen) -> None:
    if state.down:
        out.series(name, _q("up{SERVICE}", name), 1.0, 0.0)
        return
    restart = state.leak_mb >= 1.0
    out.series(
        name, _q("up{SERVICE}", name), 1.0, 0.0 if restart and out.rng.random() < 0.3 else 1.0
    )
    if state.quiet_metrics:
        return
    out.series(
        name,
        _q(
            'sum(rate(http_requests_total{SERVICE,status=~"5.."}[1m])) / '
            "sum(rate(http_requests_total{SERVICE}[1m]))",
            name,
        ),
        0.0,
        seen.errors,
    )
    out.series(
        name,
        _q(
            "histogram_quantile(0.95, sum by (le) "
            "(rate(http_request_duration_seconds_bucket{SERVICE}[1m])))",
            name,
        ),
        BASE_LATENCY_S,
        seen.latency_s,
    )
    growth = min(state.leak_mb * RPS * 240 * 1e6, 180e6)
    out.series(
        name, _q("process_resident_memory_bytes{SERVICE}", name), BASE_MEMORY, BASE_MEMORY + growth
    )
    out.series(
        name,
        _q(
            "histogram_quantile(0.95, sum by (le) "
            "(rate(db_query_duration_seconds_bucket{SERVICE}[1m])))",
            name,
        ),
        BASE_DB_S,
        BASE_DB_S + state.db_s,
    )
    for (target, reason), rate in seen.calls.items():
        out.series(
            name,
            _q("sum by (target, reason) (rate(dependency_errors_total{SERVICE}[1m]))", name),
            0.0,
            rate,
            labels=f'{{reason="{reason}",target="{target}"}}',
        )


def _logs(out: Collector, name: str, state: State, seen: Seen) -> None:
    if state.quiet_logs or state.down or out.rng.random() < DROP:
        return
    if state.config_message:
        for _ in range(3):
            out.log(
                name, "error", "unhandled error", error=f"Traceback ...\n{state.config_message}"
            )
    elif state.errors >= 0.005:
        for _ in range(3 if state.errors >= 0.05 else 1):
            out.log(name, "error", "unhandled error")
    for (target, reason), _rate in seen.calls.items():
        out.log(name, "error", f"call to {target} failed", target=target, reason=reason)
    if state.db_s > 1.0:
        out.log(name, "warning", "slow query", query="select", ms=f"{state.db_s * 1000:.0f}")
    if state.noise_message:
        for _ in range(3):
            out.log(name, "error", state.noise_message)


# ---------------------------------------------------------------------- systems


def ranking_context(scenario: Scenario, deps: dict[str, tuple[str, ...]]) -> RankingContext:
    alert = scenario.expected_alert
    return RankingContext(
        alert_service=alert.service,
        alert_start=T0,
        upstreams=frozenset(reachable(deps, alert.service)[1:]),
        alert_name=alert.alertname,
        dependencies=deps,
    )


def alert_only(scenario: Scenario) -> list[Candidate]:
    alert = scenario.expected_alert
    return [
        Candidate(service=alert.service, category=c)
        for c in ALERT_CATEGORIES.get(alert.alertname, ())
    ]


def telemetry_only(
    scenario: Scenario, evidence: Sequence[Evidence], deps: dict[str, tuple[str, ...]]
) -> list[Candidate]:
    alert = scenario.expected_alert
    found = assess(read(evidence, T0), alert.alertname, alert.service, deps)
    if insufficient(found, alert.service) or not found.hypotheses:
        return []
    return [
        Candidate(service=h.service, category=h.category.value, confidence=h.support)
        for h in found.hypotheses
    ]


@dataclass(frozen=True)
class SyntheticInvestigator:
    """A stated noise model of a model-driven investigator (see the module docstring).

    For each investigated service with anything unusual in its metrics it writes one claim.
    It names the category the evidence shows with probability ``right_category``, and otherwise
    one of the alert's usual categories. It calls the claim a cause with probability
    ``alert_cause`` for the alerting service and ``other_cause`` for the others, and is often
    sure of itself either way.
    """

    right_category: float = 0.45
    alert_cause: float = 0.75
    other_cause: float = 0.45

    def findings(
        self,
        scenario: Scenario,
        by_service: dict[str, list[Evidence]],
        rng: random.Random,
        deps: dict[str, tuple[str, ...]],
    ) -> list[Finding]:
        alert = scenario.expected_alert
        states = faulted(scenario, deps)
        out: list[Finding] = []
        for service, items in by_service.items():
            unusual = [e for e in items if e.source in {"prometheus", "loki"}]
            seen = observe(states, deps)[service]
            if not unusual or (
                seen.errors < 0.05
                and seen.latency_s < 0.4
                and not states[service].leak_mb
                and not states[service].down
            ):
                continue
            truth = _visible_category(states[service])
            guesses = ALERT_CATEGORIES.get(alert.alertname, ("application",))
            category = truth if rng.random() < self.right_category else rng.choice(guesses)
            cause = self.alert_cause if service == alert.service else self.other_cause
            out.append(
                Finding(
                    step_id=f"metrics-{service}",
                    claim=f"{service} is failing ({category})",
                    service=service,
                    category=RootCauseCategory(category),
                    role=CausalRole.CAUSE if rng.random() < cause else CausalRole.UNCERTAIN,
                    confidence=round(rng.uniform(0.6, 0.95), 2),
                    evidence=tuple(unusual[:4]),
                )
            )
        return out


def _visible_category(state: State) -> str:
    if state.down:
        return "availability"
    if state.commit and (state.errors or state.latency_s):
        return "code_change"
    if state.config_message:
        return "config"
    if state.leak_mb:
        return "resource"
    if state.db_s:
        return "database"
    if state.timeout_target:
        return "network"
    return "application"


def replay(
    scenario: Scenario,
    findings: list[Finding],
    evidence: Sequence[Evidence],
    deps: dict[str, tuple[str, ...]],
    telemetry: bool,
) -> tuple[list[Candidate], float]:
    started = time.perf_counter()
    report = build_report(
        findings, [], ranking_context(scenario, deps), evidence if telemetry else ()
    )
    took = time.perf_counter() - started
    if report.root_cause is None:
        return [], took
    named = report.confidence if telemetry else (report.model_confidence or 0.0)
    return [
        Candidate(
            service=f.service,
            category=f.category.value if f.category else None,
            confidence=named if i == 0 else 0.0,
        )
        for i, f in enumerate(report.findings)
    ], took


# ---------------------------------------------------------------------- scoring


@dataclass
class Tally:
    scores: list[Score] = field(default_factory=list)
    calibration: list[tuple[float, bool]] = field(default_factory=list)
    seconds: list[float] = field(default_factory=list)

    def add(
        self, system: str, scenario: Scenario, repeat: int, candidates: list[Candidate]
    ) -> Score:
        diagnosis = Diagnosis(
            system=system,
            scenario_id=scenario.id,
            repeat=repeat,
            status="ok",
            candidates=candidates,
        )
        result = score(diagnosis, scenario.root_cause)
        self.scores.append(result)
        if candidates and not scenario.root_cause.expect_no_cause:
            self.calibration.append((candidates[0].confidence, result.top1))
        return result

    def rate(self, attribute: str) -> float:
        values = [bool(getattr(s, attribute)) for s in self.scores]
        return 100 * sum(values) / len(values) if values else 0.0

    def brier(self) -> float | None:
        if not self.calibration or not any(p for p, _ in self.calibration):
            return None
        return statistics.fmean((p - float(ok)) ** 2 for p, ok in self.calibration)

    def ece(self, bins: int = 10) -> float | None:
        if not self.calibration or not any(p for p, _ in self.calibration):
            return None
        total, error = len(self.calibration), 0.0
        for b in range(bins):
            low, high = b / bins, (b + 1) / bins
            inside = [
                (p, ok)
                for p, ok in self.calibration
                if low <= p < high or (b == bins - 1 and p == 1.0)
            ]
            if inside:
                gap = statistics.fmean(p for p, _ in inside) - statistics.fmean(
                    float(o) for _, o in inside
                )
                error += len(inside) / total * abs(gap)
        return error


def run(
    path: Path = BENCHMARK_PATH, repeats: int = 3, seed: int = 7
) -> tuple[dict[str, Tally], list[dict[str, object]]]:
    catalog = load_catalog(path)
    deps = dependencies()
    tallies = {
        name: Tally() for name in ("alert-only", "telemetry", "replay-before", "replay-after")
    }
    rows: list[dict[str, object]] = []
    investigator = SyntheticInvestigator()
    for scenario in catalog.scenarios:
        for repeat in range(1, repeats + 1):
            rng = random.Random(f"{seed}:{scenario.id}:{repeat}")
            evidence, by_service = collect(scenario, deps, rng)
            findings = investigator.findings(scenario, by_service, rng, deps)
            got = {
                "alert-only": alert_only(scenario),
                "telemetry": telemetry_only(scenario, evidence, deps),
            }
            got["replay-before"], _ = replay(scenario, findings, evidence, deps, telemetry=False)
            got["replay-after"], took = replay(scenario, findings, evidence, deps, telemetry=True)
            tallies["replay-after"].seconds.append(took)
            for system, candidates in got.items():
                result = tallies[system].add(system, scenario, repeat, candidates)
                rows.append(
                    {
                        "system": system,
                        "scenario": scenario.id,
                        "repeat": repeat,
                        "top1": result.top1,
                        "top3": result.top3,
                        "service_top1": result.service_top1,
                        "abstained": result.abstained,
                        "first": (
                            f"{candidates[0].service}/{candidates[0].category}"
                            if candidates
                            else None
                        ),
                    }
                )
    return tallies, rows


def table(tallies: dict[str, Tally]) -> str:
    names = list(tallies)
    lines = [
        "| Metric | " + " | ".join(names) + " |",
        "| --- | " + " | ".join("---:" for _ in names) + " |",
    ]

    def row(label: str, values: list[str]) -> None:
        lines.append(f"| {label} | " + " | ".join(values) + " |")

    for label, attr in (
        ("Top-1 service accuracy (%)", "service_top1"),
        ("Top-3 service accuracy (%)", "service_top3"),
        ("Top-1 root-cause accuracy (%)", "top1"),
        ("Top-3 root-cause accuracy (%)", "top3"),
        ("No root cause named (%)", "abstained"),
    ):
        row(label, [f"{tallies[n].rate(attr):.1f}" for n in names])
    row(
        "Brier score of the named cause (lower is better)",
        [f"{b:.3f}" if (b := tallies[n].brier()) is not None else "n/a" for n in names],
    )
    row(
        "Expected calibration error (lower is better)",
        [f"{e:.3f}" if (e := tallies[n].ece()) is not None else "n/a" for n in names],
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--name", default="offline")
    parser.add_argument("--catalog", type=Path, default=BENCHMARK_PATH)
    args = parser.parse_args(argv)
    tallies, rows = run(args.catalog, args.repeats, args.seed)
    scenarios = len({r["scenario"] for r in rows})
    text = (
        f"Offline benchmark: {scenarios} scenarios x {args.repeats} repeats, seed {args.seed}\n\n"
        + table(tallies)
    )
    seconds = tallies["replay-after"].seconds
    if seconds:
        text += (
            f"\n\nReport building with telemetry: median "
            f"{statistics.median(seconds) * 1000:.2f} ms, max {max(seconds) * 1000:.2f} ms.\n"
        )
    print(text)
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{args.name}.md").write_text(text, encoding="utf-8")
    (RESULTS / f"{args.name}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
