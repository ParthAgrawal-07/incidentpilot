"""Reading telemetry signals out of a run's evidence (ADR-0043).

The investigators already put every metric series, log line and commit they read into the
run's evidence store. This module reads that store again, without a model, and turns each
observation into a typed ``Signal``: the payments error ratio jumped, orders' calls to inventory
time out, inventory's database queries slowed down, a commit landed on payments just before
the alert. ``domain.causal`` reasons over the signals to say which service is the cause and
which are only symptoms, and which kind of fault it is.

Only the observation's own text is read: the query it answered (PromQL, LogQL or the commit
query) and the summary the tool wrote. Nothing here trusts a model's words. Everything here is
pure.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.material import CHANGES_SOURCE, LOGS_SOURCE, METRICS_SOURCE

METRICS = frozenset({"prometheus", METRICS_SOURCE})
LOGS = frozenset({"loki", LOGS_SOURCE})
CHANGES = frozenset({"git", CHANGES_SOURCE})
"""The sources whose evidence can be read: ours, and what a person gave us (ADR-0072)."""


class SignalKind(StrEnum):
    """What a piece of telemetry says happened to a service."""

    ERRORS = "errors"
    """Its share of 5xx responses rose."""
    LATENCY = "latency"
    """Its p95 response time rose."""
    DB_LATENCY = "db_latency"
    """Its database queries got slower."""
    MEMORY_GROWTH = "memory_growth"
    """Its resident memory grew steadily."""
    DOWN = "down"
    """Prometheus could not scrape it: the process is gone."""
    DEPENDENCY_TIMEOUT = "dependency_timeout"
    """Its calls to ``target`` time out."""
    DEPENDENCY_ERRORS = "dependency_errors"
    """Its calls to ``target`` fail."""
    CONFIG_ERROR = "config_error"
    """It logs errors about an invalid configuration value."""
    RECENT_CHANGE = "recent_change"
    """A commit changed its code shortly before the alert."""


INTRINSIC = frozenset(
    {
        SignalKind.DB_LATENCY,
        SignalKind.MEMORY_GROWTH,
        SignalKind.DOWN,
        SignalKind.CONFIG_ERROR,
    }
)
"""Signals a service cannot inherit from a dependency: they point at the service itself."""

ANOMALIES = INTRINSIC | {SignalKind.ERRORS, SignalKind.LATENCY}
"""Signals that say the service itself is unhealthy (as opposed to its calls or its history)."""

DEPENDENCY = frozenset({SignalKind.DEPENDENCY_TIMEOUT, SignalKind.DEPENDENCY_ERRORS})

MIN_ERROR_LINES = 2
"""Error lines needed before logs alone count as a rise in errors."""

_FAMILY: dict[SignalKind, str] = {
    SignalKind.ERRORS: "errors",
    SignalKind.LATENCY: "latency",
    SignalKind.DB_LATENCY: "db_latency",
    SignalKind.DEPENDENCY_TIMEOUT: "dependency",
    SignalKind.DEPENDENCY_ERRORS: "dependency",
}
"""The metric series that shows the same thing as a log-derived signal."""

METRIC_WEIGHT = 1.0
LOG_WEIGHT = 0.6
"""A log line is weaker evidence than a metric series: one line can be noise."""

ERROR_RATIO_MIN = 0.05
"""Below 5% errors a service is treated as healthy (the benchmark's noise faults stay under)."""
LATENCY_MIN_S = 0.4
LATENCY_RISE = 2.5
DB_LATENCY_MIN_S = 0.15
DB_LATENCY_RISE = 3.0
MEMORY_RISE = 1.4
MEMORY_MIN_GROWTH_BYTES = 40e6
DEPENDENCY_RATE_MIN = 0.02
"""Failed calls per second below which a dependency is treated as healthy."""
CHANGE_WINDOW = timedelta(hours=2)
"""A commit this long before the alert, or less, counts as a recent change."""

_SERVICE = re.compile(r'service\s*=\s*"((?:[^"\\]|\\.)*)"')
_STAT = re.compile(r"\b(last|min|max|mean) (-?[0-9.]+(?:e[-+]?[0-9]+)?)", re.IGNORECASE)
_LABELS = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
_COMMITS = re.compile(r"^commits to (\S+) since ")
_CONFIG = re.compile(
    r"(?i)(invalidconfig|invalid config|bad config|config(?:uration)? value|"
    r"must be between|could not convert|invalid literal for)"
)
_CALL_FAILED = re.compile(r"(?i)call to (\S+) failed")


class Signal(BaseModel):
    """One thing the telemetry shows about one service, and the observation that shows it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str
    kind: SignalKind
    evidence_id: str | None = None
    at: datetime
    weight: float = Field(default=METRIC_WEIGHT, gt=0, le=1)
    magnitude: float = Field(default=0.0, ge=0)
    """How far past its threshold it went (ratio, seconds, bytes or calls per second)."""
    target: str | None = None
    """For a dependency signal, the service being called."""
    detail: str = ""


class Coverage(BaseModel):
    """Which services the run actually has telemetry for. A service with no metric series and
    no log lines is silent: its health is unknown, which is not the same as healthy."""

    model_config = ConfigDict(frozen=True)

    metrics: frozenset[str] = frozenset()
    logs: frozenset[str] = frozenset()
    scraped: frozenset[str] = frozenset()
    """Services Prometheus had any series for, ``up`` included: the run looked at them."""

    def silent(self, service: str) -> bool:
        return service not in self.metrics and service not in self.logs

    def silent_when_looked_at(self, service: str) -> bool:
        """The run asked about the service and got nothing but ``up`` back."""
        return service in self.scraped and self.silent(service)


class Telemetry(BaseModel):
    """Every signal read from a run's evidence, and what the run could see."""

    model_config = ConfigDict(frozen=True)

    signals: tuple[Signal, ...] = ()
    coverage: Coverage = Coverage()

    def of(self, service: str) -> tuple[Signal, ...]:
        return tuple(s for s in self.signals if s.service == service)

    def kinds(self, service: str) -> frozenset[SignalKind]:
        return frozenset(s.kind for s in self.of(service))

    def services(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s.service for s in self.signals))


def _stats(summary: str) -> dict[str, float]:
    found: dict[str, float] = {}
    for name, value in _STAT.findall(summary):
        try:
            found.setdefault(name.lower(), float(value))
        except ValueError:  # pragma: no cover - the pattern only matches numbers
            continue
    return found


def _labels(summary: str) -> dict[str, str]:
    head = summary.split(":", 1)[0] if summary.startswith("{") else ""
    return dict(_LABELS.findall(head))


def _service_of(query: str, labels: dict[str, str]) -> str | None:
    if service := labels.get("service"):
        return service
    match = _SERVICE.search(query)
    return match.group(1) if match else None


def _rose(stats: dict[str, float], floor: float, rise: float) -> float | None:
    """How far the series' peak rose over its low point, if it crossed ``floor``."""
    peak, low = stats.get("max"), stats.get("min")
    if peak is None or peak < floor:
        return None
    if low is None or low <= 0 or peak >= rise * low:
        return peak
    return None


def family(query: str) -> str | None:
    """Which kind of series a PromQL query reads."""
    if "dependency_errors_total" in query:
        return "dependency"
    if "db_query_duration_seconds" in query:
        return "db_latency"
    if "http_request_duration_seconds" in query:
        return "latency"
    if "http_requests_total" in query:
        return "errors"
    if "process_resident_memory_bytes" in query:
        return "memory"
    return None


def metric_signals(item: Evidence) -> tuple[str | None, list[Signal]]:
    """The service a Prometheus series is about, and what it shows."""
    query, stats, labels = item.query, _stats(item.summary), _labels(item.summary)
    service = _service_of(query, labels)
    if service is None or not stats:
        return None, []

    def signal(kind: SignalKind, magnitude: float, **extra: str | None) -> Signal:
        return Signal(
            service=service,
            kind=kind,
            evidence_id=item.id,
            at=item.observed_at,
            magnitude=round(max(magnitude, 0.0), 6),
            **extra,  # type: ignore[arg-type]
        )

    found: list[Signal] = []
    if "dependency_errors_total" in query:
        rate = stats.get("max", 0.0)
        target = labels.get("target")
        if rate >= DEPENDENCY_RATE_MIN and target:
            kind = (
                SignalKind.DEPENDENCY_TIMEOUT
                if labels.get("reason") == "timeout"
                else SignalKind.DEPENDENCY_ERRORS
            )
            found.append(signal(kind, rate, target=target))
    elif "db_query_duration_seconds" in query:
        if (peak := _rose(stats, DB_LATENCY_MIN_S, DB_LATENCY_RISE)) is not None:
            found.append(signal(SignalKind.DB_LATENCY, peak))
    elif "http_request_duration_seconds" in query:
        if (peak := _rose(stats, LATENCY_MIN_S, LATENCY_RISE)) is not None:
            found.append(signal(SignalKind.LATENCY, peak))
    elif "http_requests_total" in query and "5.." in query:
        if stats.get("max", 0.0) >= ERROR_RATIO_MIN:
            found.append(signal(SignalKind.ERRORS, stats["max"]))
    elif "process_resident_memory_bytes" in query:
        peak, low = stats.get("max", 0.0), stats.get("min", 0.0)
        if low > 0 and peak >= MEMORY_RISE * low and peak - low >= MEMORY_MIN_GROWTH_BYTES:
            found.append(signal(SignalKind.MEMORY_GROWTH, peak - low))
    elif re.match(r"^\s*up\s*\{", query):
        last, mean = stats.get("last"), stats.get("mean", 1.0)
        if last == 0 or (stats.get("min") == 0 and mean < 0.7):
            found.append(signal(SignalKind.DOWN, 1.0 - mean))
        return None, found  # `up` alone says nothing about the service's own metrics
    return service, found


def _log_record(summary: str) -> tuple[str | None, dict[str, object]]:
    service, _, rest = summary.partition(": ")
    try:
        record = json.loads(rest)
    except ValueError:
        return (service or None), {"message": rest}
    if not isinstance(record, dict):
        return (service or None), {"message": rest}
    return str(record.get("service") or service or "") or None, record


def log_signals(item: Evidence) -> tuple[str | None, list[Signal]]:
    """The service a log line came from, and what the line shows."""
    service, record = _log_record(item.summary)
    if service is None:
        return None, []
    level = str(record.get("level", "")).lower()
    message = str(record.get("message", ""))
    text = f"{message} {record.get('error', '')} {record.get('detail', '')}"

    def signal(kind: SignalKind, **extra: str | None) -> Signal:
        return Signal(
            service=service,
            kind=kind,
            evidence_id=item.id,
            at=item.observed_at,
            weight=LOG_WEIGHT,
            magnitude=1.0,
            detail=message[:120],
            **extra,
        )

    found: list[Signal] = []
    if level in {"error", "critical"} and _CONFIG.search(text):
        found.append(signal(SignalKind.CONFIG_ERROR))
    elif call := _CALL_FAILED.search(message):
        target = str(record.get("target") or call.group(1))
        kind = (
            SignalKind.DEPENDENCY_TIMEOUT
            if str(record.get("reason")) == "timeout"
            else SignalKind.DEPENDENCY_ERRORS
        )
        found.append(signal(kind, target=target))
    elif message == "slow query":
        found.append(signal(SignalKind.DB_LATENCY))
    elif level in {"error", "critical"} and "unhandled error" in message:
        found.append(signal(SignalKind.ERRORS))
    return service, found


def commit_signals(item: Evidence, alert_start: datetime) -> list[Signal]:
    """A commit to the service shortly before the alert."""
    match = _COMMITS.match(item.query)
    if match is None or not item.id or not item.id.startswith("commit:"):
        return []
    if not alert_start - CHANGE_WINDOW <= item.observed_at <= alert_start:
        return []
    return [
        Signal(
            service=match.group(1),
            kind=SignalKind.RECENT_CHANGE,
            evidence_id=item.id,
            at=item.observed_at,
            magnitude=(alert_start - item.observed_at).total_seconds(),
            detail=item.summary[:120],
        )
    ]


def read(evidence: Iterable[Evidence], alert_start: datetime) -> Telemetry:
    """Every signal in the evidence, and which services had metrics or logs at all."""
    signals: list[Signal] = []
    metrics: set[str] = set()
    logs: set[str] = set()
    families: set[tuple[str, str | None]] = set()
    scraped: set[str] = set()
    seen: set[str] = set()
    for item in evidence:
        key = item.id or f"{item.source}:{item.query}:{item.summary}"
        if key in seen:
            continue
        seen.add(key)
        if item.source in METRICS:
            service, found = metric_signals(item)
            scraped.update(s.service for s in found)
            if (named := _service_of(item.query, _labels(item.summary))) is not None:
                scraped.add(named)
            if service is not None:
                metrics.add(service)
                families.add((service, family(item.query)))
        elif item.source in LOGS:
            service, found = log_signals(item)
            if service is not None:
                logs.add(service)
        elif item.source in CHANGES:
            found = commit_signals(item, alert_start)
        else:
            continue
        signals.extend(found)
    # A metric series is the better witness. Where the series for a signal exists, a log line
    # of the same kind adds nothing, and a few error lines from a service whose error ratio
    # looks healthy are noise. Log lines stand in only where the series is missing, and
    # a single error line is not enough.
    errors_logged = Counter(
        s.service for s in signals if s.weight < METRIC_WEIGHT and s.kind is SignalKind.ERRORS
    )
    kept = [
        s
        for s in signals
        if s.weight >= METRIC_WEIGHT
        or (
            (s.service, _FAMILY.get(s.kind)) not in families
            and (s.kind is not SignalKind.ERRORS or errors_logged[s.service] >= MIN_ERROR_LINES)
        )
    ]
    return Telemetry(
        signals=tuple(kept),
        coverage=Coverage(
            metrics=frozenset(metrics), logs=frozenset(logs), scraped=frozenset(scraped)
        ),
    )


__all__ = [
    "ANOMALIES",
    "DEPENDENCY",
    "INTRINSIC",
    "Coverage",
    "Signal",
    "SignalKind",
    "Telemetry",
    "commit_signals",
    "log_signals",
    "metric_signals",
    "read",
]
