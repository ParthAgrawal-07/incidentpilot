"""Which service is the cause, which are symptoms, and what kind of fault it is (ADR-0043).

``domain.telemetry`` reads signals out of the evidence; this module reasons over them with the
service catalog's dependency graph:

* A service whose trouble is explained by a failing service it calls is a *symptom*: orders
  returns 502 because its calls to payments fail and payments' own error ratio rose. A symptom
  keeps its signals but is never the cause, unless it also shows a signal it cannot inherit
  (slow database queries, memory growth, being down or a configuration error).
* A service whose calls to a healthy dependency time out has a *network* problem between the
  two (either end is acceptable).
* A failing dependency with no metrics and no logs at all is *silent*: its health is unknown,
  so the run has too little evidence to name it, or anything upstream of it, as the cause.
* Every other unhealthy service is a *root candidate*, and its own signals decide the category:
  down, then a recent change, a configuration error, memory growth, slow queries, a timeout to a
  healthy dependency, and otherwise an application fault.

The result is a ranked list of hypotheses with a support score from 0 to 1. Nothing here calls a
model, and everything is pure.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.findings import RootCauseCategory
from incidentpilot.domain.telemetry import (
    ANOMALIES,
    DEPENDENCY,
    INTRINSIC,
    Signal,
    SignalKind,
    Telemetry,
)

BASE_SUPPORT: dict[RootCauseCategory, float] = {
    RootCauseCategory.AVAILABILITY: 0.95,
    RootCauseCategory.CODE_CHANGE: 0.8,
    RootCauseCategory.CONFIG: 0.85,
    RootCauseCategory.RESOURCE: 0.9,
    RootCauseCategory.DATABASE: 0.85,
    RootCauseCategory.NETWORK: 0.8,
    RootCauseCategory.APPLICATION: 0.7,
}
"""How strongly the deciding signal alone points at its category."""

ALERT_AFFINITY: dict[str, frozenset[SignalKind]] = {
    "HighErrorRate": frozenset(
        {
            SignalKind.ERRORS,
            SignalKind.CONFIG_ERROR,
            SignalKind.DOWN,
            SignalKind.DEPENDENCY_TIMEOUT,
            SignalKind.DEPENDENCY_ERRORS,
        }
    ),
    "HighLatency": frozenset({SignalKind.LATENCY, SignalKind.DB_LATENCY}),
    "MemoryGrowth": frozenset({SignalKind.MEMORY_GROWTH}),
    "ServiceDown": frozenset({SignalKind.DOWN}),
}
"""Signals that explain each alert. A candidate whose signals explain the alert ranks first
when two faults are active at once."""

AFFINITY_BONUS = 0.08
LOG_ONLY_PENALTY = 0.15
"""A candidate seen only in log lines, with no metric behind it, is less certain."""
DECISIVE_SUPPORT = 0.6
DECISIVE_MARGIN = 0.15


class Hypothesis(BaseModel):
    """One possible root cause the telemetry supports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str
    category: RootCauseCategory
    support: float = Field(ge=0.0, le=1.0)
    also: tuple[str, ...] = ()
    """Other services the same diagnosis can be pinned on (the far end of a bad link)."""
    evidence_ids: tuple[str, ...] = ()
    reason: str
    explains_alert: bool = True
    """Its signals are the kind the alert fires on (errors for HighErrorRate, and so on)."""


class Assessment(BaseModel):
    """What the telemetry says about the incident as a whole."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hypotheses: tuple[Hypothesis, ...] = ()
    """Best first."""
    symptoms: tuple[str, ...] = ()
    """Unhealthy services whose trouble is explained by a failing dependency."""
    silent: tuple[str, ...] = ()
    """Failing dependencies with no telemetry at all."""
    notes: tuple[str, ...] = ()

    @property
    def top(self) -> Hypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None

    @property
    def decisive(self) -> bool:
        """One hypothesis clearly leads: strong support and a clear margin over the next."""
        top = self.top
        if top is None or top.support < DECISIVE_SUPPORT:
            return False
        rest = [h for h in self.hypotheses[1:] if h.service != top.service]
        return not rest or rest[0].support <= top.support - DECISIVE_MARGIN

    def for_service(self, service: str | None) -> Hypothesis | None:
        """The best hypothesis about ``service``, counting the far end of a bad link too."""
        if service is None:
            return None
        for hypothesis in self.hypotheses:
            if hypothesis.service == service or service in hypothesis.also:
                return hypothesis
        return None

    def agrees(self, service: str | None, category: RootCauseCategory | None) -> float:
        """Support for exactly this service and category, 0 when the telemetry does not back it."""
        for hypothesis in self.hypotheses:
            if hypothesis.category is category and (
                hypothesis.service == service or service in hypothesis.also
            ):
                return hypothesis.support
        return 0.0

    def is_symptom(self, service: str | None) -> bool:
        return (
            service is not None
            and service in self.symptoms
            and not any(h.service == service for h in self.hypotheses)
        )


def _ids(signals: Sequence[Signal]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(s.evidence_id for s in signals if s.evidence_id))


def _failing(telemetry: Telemetry, service: str) -> bool:
    """The service itself shows trouble (its calls failing does not count)."""
    return bool(telemetry.kinds(service) & ANOMALIES)


def _explained_by(
    telemetry: Telemetry, service: str, dependencies: Mapping[str, Sequence[str]]
) -> str | None:
    """A failing service ``service`` calls that explains its trouble, if any."""
    own = telemetry.of(service)
    called = [s.target for s in own if s.kind in DEPENDENCY and s.target]
    for target in called:
        if _failing(telemetry, target) or telemetry.coverage.silent(target):
            return target
    for target in dependencies.get(service, ()):
        if _failing(telemetry, target) or telemetry.coverage.silent_when_looked_at(target):
            return target
    return None


def _category(
    telemetry: Telemetry, service: str
) -> tuple[RootCauseCategory, tuple[Signal, ...], str, tuple[str, ...]] | None:
    """The category the service's own signals point at, the signals behind it, a reason and
    any other service the diagnosis may name."""
    signals = telemetry.of(service)
    kinds = {s.kind for s in signals}

    def of(*wanted: SignalKind) -> tuple[Signal, ...]:
        return tuple(s for s in signals if s.kind in wanted)

    if SignalKind.DOWN in kinds:
        return RootCauseCategory.AVAILABILITY, of(SignalKind.DOWN), f"{service} is down", ()
    symptoms = kinds & {SignalKind.ERRORS, SignalKind.LATENCY, SignalKind.CONFIG_ERROR}
    if SignalKind.RECENT_CHANGE in kinds and symptoms:
        return (
            RootCauseCategory.CODE_CHANGE,
            of(SignalKind.RECENT_CHANGE, *symptoms),
            f"{service} changed shortly before its {', '.join(sorted(symptoms))} rose",
            (),
        )
    if SignalKind.CONFIG_ERROR in kinds:
        return (
            RootCauseCategory.CONFIG,
            of(SignalKind.CONFIG_ERROR, SignalKind.ERRORS),
            f"{service} logs errors about an invalid configuration value",
            (),
        )
    if SignalKind.MEMORY_GROWTH in kinds:
        return (
            RootCauseCategory.RESOURCE,
            of(SignalKind.MEMORY_GROWTH),
            f"{service}'s memory keeps growing",
            (),
        )
    if SignalKind.DB_LATENCY in kinds:
        return (
            RootCauseCategory.DATABASE,
            of(SignalKind.DB_LATENCY, SignalKind.LATENCY),
            f"{service}'s database queries slowed down",
            (),
        )
    timeouts = [
        s
        for s in signals
        if s.kind is SignalKind.DEPENDENCY_TIMEOUT
        and s.target
        and not _failing(telemetry, s.target)
        and not telemetry.coverage.silent(s.target)
    ]
    if timeouts:
        targets = tuple(dict.fromkeys(s.target for s in timeouts if s.target))
        return (
            RootCauseCategory.NETWORK,
            tuple(timeouts) + of(SignalKind.ERRORS),
            f"{service}'s calls to {', '.join(targets)} time out while "
            f"{'it stays' if len(targets) == 1 else 'they stay'} healthy",
            targets,
        )
    if kinds & {SignalKind.ERRORS, SignalKind.LATENCY}:
        shown = sorted(k.value for k in kinds & {SignalKind.ERRORS, SignalKind.LATENCY})
        return (
            RootCauseCategory.APPLICATION,
            of(SignalKind.ERRORS, SignalKind.LATENCY),
            f"{service}'s own {' and '.join(shown)} rose with no slow queries, memory growth, "
            "configuration error or recent change in view",
            (),
        )
    return None


def _support(
    category: RootCauseCategory,
    signals: Sequence[Signal],
    alert_name: str,
    service: str,
    alert_service: str,
) -> float:
    support = BASE_SUPPORT[category]
    if all(s.weight < 1.0 for s in signals if s.kind is not SignalKind.RECENT_CHANGE):
        support -= LOG_ONLY_PENALTY
    if {s.kind for s in signals} & ALERT_AFFINITY.get(alert_name, frozenset()):
        support += AFFINITY_BONUS
    if service == alert_service:
        support += 0.02  # ties go to the service the alert names
    return round(min(max(support, 0.0), 1.0), 4)


def assess(
    telemetry: Telemetry,
    alert_name: str,
    alert_service: str,
    dependencies: Mapping[str, Sequence[str]],
) -> Assessment:
    """Rank the services the telemetry implicates, and say which are only symptoms."""
    hypotheses: list[Hypothesis] = []
    symptoms: list[str] = []
    silent: list[str] = []
    notes: list[str] = []
    for service in telemetry.services():
        kinds = telemetry.kinds(service)
        if not kinds & (ANOMALIES | DEPENDENCY):
            continue
        cause = _explained_by(telemetry, service, dependencies)
        if cause is not None and not kinds & INTRINSIC:
            symptoms.append(service)
            if telemetry.coverage.silent(cause) and cause not in silent:
                silent.append(cause)
                notes.append(
                    f"{service}'s calls to {cause} fail, but {cause} has no metrics or logs"
                )
            else:
                notes.append(f"{service} is a symptom of {cause}")
            continue
        found = _category(telemetry, service)
        if found is None:
            continue
        category, behind, reason, also = found
        wanted = ALERT_AFFINITY.get(alert_name)
        hypotheses.append(
            Hypothesis(
                service=service,
                category=category,
                support=_support(category, behind, alert_name, service, alert_service),
                also=also,
                evidence_ids=_ids(behind),
                reason=reason,
                explains_alert=wanted is None or bool(kinds & wanted),
            )
        )
    # With two faults at once, the one whose signals explain the alert comes first.
    hypotheses.sort(key=lambda h: (h.explains_alert, h.support), reverse=True)
    return Assessment(
        hypotheses=tuple(hypotheses),
        symptoms=tuple(symptoms),
        silent=tuple(silent),
        notes=tuple(notes),
    )


def insufficient(assessment: Assessment, alert_service: str) -> str | None:
    """Why the telemetry is too thin to name any cause, or None when it is not."""
    if assessment.silent and not assessment.hypotheses:
        names = ", ".join(assessment.silent)
        return (
            f"the failing dependency {names} has no metrics or logs, so its health and the "
            "kind of fault cannot be checked"
        )
    if not assessment.hypotheses and alert_service in assessment.symptoms:
        return f"{alert_service} is only a symptom, and the service behind it could not be seen"
    return None


__all__ = [
    "Assessment",
    "Hypothesis",
    "assess",
    "insufficient",
]
