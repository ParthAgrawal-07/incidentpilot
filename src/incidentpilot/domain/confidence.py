"""How sure the report is, worked out from evidence rather than taken from the model (ADR-0043).

A model's own confidence is poorly calibrated: it says 0.9 about a symptom as readily as about
the cause. The report's confidence is built instead from things that can be checked: whether
the metrics and logs point at the same service and kind of fault on their own, the critic's
causal role, how many independent sources back the claim, how far the claim leads the next
different one, and whether the telemetry shows its service to be only a symptom. The model's
number still counts, a little.

The result is a probability-like score and one of four levels a person can act on:

* ``high``: act on it; fixes may be proposed.
* ``medium``: probably right; check the evidence before acting.
* ``low``: a lead, not a diagnosis; nothing is proposed.
* ``insufficient_evidence``: no cause is named, and the report says what is missing.

The weights are fixed numbers, set by hand and checked against the offline benchmark
(``make bench-offline``), not fitted to the live benchmark. Everything here is pure.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.causal import Assessment
from incidentpilot.domain.findings import CausalRole, Finding
from incidentpilot.domain.ranking import RankedCandidate

BASE = 0.2
TELEMETRY_WEIGHT = 0.45
ROLE_WEIGHT: dict[CausalRole | None, float] = {
    CausalRole.CAUSE: 0.12,
    None: 0.06,
    CausalRole.CONTRIBUTOR: 0.0,
    CausalRole.UNCERTAIN: 0.0,
    CausalRole.SYMPTOM: -0.1,
}
SOURCE_WEIGHT = 0.04
MAX_SOURCES = 3
CLEAR_MARGIN = 2.0
SOME_MARGIN = 1.0
MARGIN_WEIGHT = (0.08, 0.04)
SYMPTOM_WEIGHT = -0.3
UNCHECKED_WEIGHT = 0.15
"""No metric or log signal to check against: no evidence for the claim, but none against it."""
DISAGREES_WEIGHT = -0.15
"""The telemetry clearly points somewhere else."""
CONTRADICTED_WEIGHT = -0.3
MODEL_WEIGHT = 0.1
FLOOR, CEILING = 0.01, 0.99

HIGH_AT = 0.75
MEDIUM_AT = 0.5
NAME_AT = 0.2
"""Below this, the report names no cause at all."""


class Certainty(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INSUFFICIENT = "insufficient_evidence"


class Calibration(BaseModel):
    """The report's confidence, its level, and the reasons behind both."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    confidence: float = Field(ge=0.0, le=1.0)
    certainty: Certainty
    reasons: tuple[str, ...] = ()


def level(confidence: float) -> Certainty:
    if confidence >= HIGH_AT:
        return Certainty.HIGH
    if confidence >= MEDIUM_AT:
        return Certainty.MEDIUM
    if confidence >= NAME_AT:
        return Certainty.LOW
    return Certainty.INSUFFICIENT


def _margin(top: RankedCandidate, ranked: Sequence[tuple[Finding, RankedCandidate]]) -> float:
    """How far the top claim leads the best claim about a different service or fault."""
    first = ranked[0][0]
    for finding, candidate in ranked[1:]:
        if (finding.service, finding.category) != (first.service, first.category):
            return top.score - candidate.score
    return CLEAR_MARGIN


def calibrate(
    ranked: Sequence[tuple[Finding, RankedCandidate]],
    assessment: Assessment | None,
) -> Calibration:
    """The confidence in the top-ranked finding. ``ranked`` is best first and not empty."""
    top, top_score = ranked[0]
    value = BASE
    reasons: list[str] = []
    if assessment is not None and assessment.hypotheses:
        support = assessment.agrees(top.service, top.category)
        if support:
            value += TELEMETRY_WEIGHT * support
            reasons.append("the metrics and logs point at the same service and kind of fault")
        elif assessment.is_symptom(top.service):
            value += SYMPTOM_WEIGHT
            reasons.append(f"the metrics show {top.service} only fails because a dependency does")
        elif assessment.decisive and assessment.top is not None:
            value += DISAGREES_WEIGHT
            lead = assessment.top
            reasons.append(f"the metrics point at {lead.service} ({lead.category.value}) instead")
        else:
            reasons.append("the metrics neither confirm nor rule out this claim")
    elif assessment is not None and assessment.is_symptom(top.service):
        value += SYMPTOM_WEIGHT
        reasons.append(f"the metrics show {top.service} only fails because a dependency does")
    else:
        value += UNCHECKED_WEIGHT
        reasons.append("no metric or log signal was found to check the claim against")
    value += ROLE_WEIGHT[top.role]
    sources = min(len({e.source for e in top.evidence}), MAX_SOURCES)
    value += SOURCE_WEIGHT * sources
    if sources > 1:
        reasons.append(f"{sources} independent sources back it")
    margin = _margin(top_score, ranked)
    if margin >= CLEAR_MARGIN:
        value += MARGIN_WEIGHT[0]
    elif margin >= SOME_MARGIN:
        value += MARGIN_WEIGHT[1]
    else:
        reasons.append("another explanation scores almost as well")
    if top.contradicted_by:
        value += CONTRADICTED_WEIGHT
        reasons.append("some evidence contradicts it")
    value += MODEL_WEIGHT * top.confidence
    value = round(min(max(value, FLOOR), CEILING), 4)
    return Calibration(confidence=value, certainty=level(value), reasons=tuple(reasons))


__all__ = ["Calibration", "Certainty", "calibrate", "level"]
