"""Ranking root-cause candidates by causal evidence (IP-32, ADR-0028).

The critic's verified findings are ranked by a score built from signals that point at a cause
rather than a symptom: the critic's causal role, whether the claim names a kind of fault, how
many independent sources back it, whether its evidence starts before the alert, whether its
service is one the alerting service depends on, a recent change to that service's code, and
evidence the critic said contradicts it. The model's confidence only breaks ties. A claim the
critic called a cause, with nothing against it, always ranks before one it did not. Everything
here is pure.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.catalog import ServiceCatalog
from incidentpilot.domain.causal import Assessment
from incidentpilot.domain.findings import CausalRole, Finding
from incidentpilot.domain.material import CHANGES_SOURCE
from incidentpilot.domain.models import Alert

ROLE_POINTS: dict[CausalRole | None, float] = {
    CausalRole.CAUSE: 4.0,
    None: 2.0,  # reviews from before causal roles
    CausalRole.CONTRIBUTOR: 1.0,
    CausalRole.UNCERTAIN: 0.0,
    CausalRole.SYMPTOM: -2.0,
}
CATEGORY_POINTS = 0.5
"""The claim names a kind of fault, so it can be acted on (and scored)."""
SOURCE_POINTS = 1.0
"""Per independent evidence source, for at most ``MAX_SOURCES``."""
MAX_SOURCES = 3
BEFORE_ALERT_POINTS = 1.0
UPSTREAM_POINTS = 1.0
DEPLOY_POINTS = 1.0
CONTRADICTED_POINTS = -3.0
TELEMETRY_POINTS = 3.0
"""Times the telemetry's support, when the metrics and logs point at this service and kind of
fault on their own (ADR-0043)."""
SYMPTOM_POINTS = -3.0
"""The telemetry shows this service only fails because a service it calls fails."""
DEPLOY_SOURCES = frozenset({"git", CHANGES_SOURCE})
"""Evidence from the repository's history: commits and their diffs."""


class RankingContext(BaseModel):
    """What the ranking needs to know about the incident, fixed when the run is planned."""

    model_config = ConfigDict(frozen=True)

    alert_service: str
    alert_start: datetime
    upstreams: frozenset[str] = frozenset()
    """Services the alerting service depends on, directly or through others."""
    alert_name: str = ""
    dependencies: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    """What each service in the catalog calls, for telling causes from symptoms (ADR-0043)."""

    @classmethod
    def of(cls, alert: Alert, catalog: ServiceCatalog) -> RankingContext:
        return cls(
            alert_service=alert.service,
            alert_start=alert.starts_at,
            upstreams=upstreams(catalog, alert.service),
            alert_name=alert.name,
            dependencies={name: catalog.dependencies(name) for name in catalog.names},
        )


def upstreams(catalog: ServiceCatalog, service: str) -> frozenset[str]:
    """Every service ``service`` depends on, directly or not (the catalog has no cycles)."""
    seen: set[str] = set()
    todo = list(catalog.dependencies(service))
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo += catalog.dependencies(name)
    return frozenset(seen)


class RankedCandidate(BaseModel):
    """One verified finding's place in the ranking, and why."""

    model_config = ConfigDict(frozen=True)

    claim: str
    service: str | None
    score: float
    signals: tuple[str, ...] = Field(description="The signals that added to or took from it.")


def score(
    finding: Finding, context: RankingContext | None, assessment: Assessment | None = None
) -> RankedCandidate:
    """The finding's ranking score and the signals behind it."""
    points = ROLE_POINTS[finding.role]
    signals = [f"role {finding.role.value if finding.role else 'not given'} ({points:+g})"]
    if finding.category is not None:
        points += CATEGORY_POINTS
        signals.append(f"names a {finding.category.value} fault ({CATEGORY_POINTS:+g})")
    sources = min(len({item.source for item in finding.evidence}), MAX_SOURCES)
    points += sources * SOURCE_POINTS
    signals.append(f"{sources} independent source(s) ({sources * SOURCE_POINTS:+g})")
    if context is not None:
        if min(item.observed_at for item in finding.evidence) <= context.alert_start:
            points += BEFORE_ALERT_POINTS
            signals.append(f"evidence starts before the alert ({BEFORE_ALERT_POINTS:+g})")
        if finding.service in context.upstreams:
            points += UPSTREAM_POINTS
            signals.append(
                f"{context.alert_service} depends on {finding.service} ({UPSTREAM_POINTS:+g})"
            )
        if any(
            e.source in DEPLOY_SOURCES and e.observed_at <= context.alert_start
            for e in finding.evidence
        ):
            points += DEPLOY_POINTS
            signals.append(f"recent change to the code before the alert ({DEPLOY_POINTS:+g})")
    if assessment is not None:
        support = assessment.agrees(finding.service, finding.category)
        if support:
            points += TELEMETRY_POINTS * support
            signals.append(
                f"metrics and logs point at {finding.service} and a "
                f"{finding.category.value if finding.category else 'unknown'} fault "
                f"({TELEMETRY_POINTS * support:+.2f})"
            )
        elif assessment.is_symptom(finding.service):
            points += SYMPTOM_POINTS
            signals.append(
                f"{finding.service} only fails because a service it calls fails "
                f"({SYMPTOM_POINTS:+g})"
            )
    if finding.contradicted_by:
        points += CONTRADICTED_POINTS
        signals.append(
            f"contradicted by {', '.join(finding.contradicted_by)} ({CONTRADICTED_POINTS:+g})"
        )
    return RankedCandidate(
        claim=finding.claim,
        service=finding.service,
        score=round(points + finding.confidence, 4),
        signals=tuple(signals),
    )


def is_clear_cause(finding: Finding) -> bool:
    """The critic called it a cause and found nothing that speaks against it."""
    return finding.role is CausalRole.CAUSE and not finding.contradicted_by


def can_name_cause(finding: Finding) -> bool:
    """Keep legacy role-less findings eligible, but never promote a disputed claim."""
    return finding.role in (None, CausalRole.CAUSE) and not finding.contradicted_by


BACKED_SUPPORT = 0.7
"""Telemetry support at which a verified claim can be named although the critic was unsure of
its causal role (ADR-0043)."""


def is_backed(finding: Finding, assessment: Assessment | None) -> bool:
    """The critic verified the claim but was unsure it is the cause, and the metrics and logs
    show on their own that its service and kind of fault are the cause."""
    return (
        assessment is not None
        and not finding.contradicted_by
        and finding.role in (None, CausalRole.CAUSE, CausalRole.UNCERTAIN)
        and assessment.agrees(finding.service, finding.category) >= BACKED_SUPPORT
    )


def rank(
    findings: Iterable[Finding],
    context: RankingContext | None,
    assessment: Assessment | None = None,
) -> tuple[list[Finding], list[RankedCandidate]]:
    """The findings, best first, with their scores: clear causes, then the rest. Equal scores
    keep their order. A clear cause the telemetry shows to be only a symptom loses its place
    in front (ADR-0043)."""
    scored: Sequence[tuple[Finding, RankedCandidate]] = [
        (f, score(f, context, assessment)) for f in findings
    ]

    def first(finding: Finding) -> bool:
        symptom = assessment is not None and assessment.is_symptom(finding.service)
        return (is_clear_cause(finding) and not symptom) or is_backed(finding, assessment)

    ordered = sorted(scored, key=lambda pair: (first(pair[0]), pair[1].score), reverse=True)
    return [f for f, _ in ordered], [c for _, c in ordered]
