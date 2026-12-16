"""Grounding: turn an agent's drafted claims into Findings, keeping only cited ones (FR-5).

An agent's model drafts claims and cites the citation ids of the evidence it read. A claim
becomes a Finding only when it cites at least one id and every id it cites was returned by a
tool in this step. A claim that cites an id no tool returned is dropped whole, not trimmed:
an invented id means the model was not reading the evidence. Dropped claims are kept, with the
reason, so the agent can log them. Everything here is pure.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory


class ClaimDraft(BaseModel):
    """One claim as the model drafts it."""

    model_config = ConfigDict(frozen=True)

    claim: str = Field(description="One specific, checkable statement.")
    citations: list[str] = Field(
        default_factory=list, description="Citation ids of the evidence that supports it."
    )
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    category: str | None = Field(
        default=None,
        description="Root cause kind if the claim is about one: code_change, config, "
        "application, resource, database, network or availability.",
    )
    service: str | None = Field(default=None, description="Service the claim is about.")


class AgentReport(BaseModel):
    """What an investigator's model returns: a short summary and its cited claims."""

    model_config = ConfigDict(frozen=True)

    summary: str = Field(default="", description="Two or three sentences on what was found.")
    claims: list[ClaimDraft] = Field(default_factory=list)


class DroppedClaim(BaseModel):
    """A drafted claim that did not become a Finding, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim: str
    reason: str
    unknown_citations: tuple[str, ...] = ()


class Grounded(BaseModel):
    """The claims that held up, as Findings, and the ones that did not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[Finding, ...] = ()
    dropped: tuple[DroppedClaim, ...] = ()


def _category(value: str | None) -> RootCauseCategory | None:
    if value is None:
        return None
    wanted = value.strip().lower()
    for category in RootCauseCategory:
        if category.value == wanted:
            return category
    return None


def ground_claims(
    step_id: str,
    report: AgentReport,
    evidence: Mapping[str, Evidence],
    default_service: str | None,
) -> Grounded:
    """Findings for the claims that cite only evidence in ``evidence`` (by citation id)."""
    findings: list[Finding] = []
    dropped: list[DroppedClaim] = []
    for draft in report.claims:
        claim = draft.claim.strip()
        cited = tuple(dict.fromkeys(draft.citations))
        if not claim:
            dropped.append(DroppedClaim(claim="", reason="the claim is empty"))
            continue
        if not cited:
            dropped.append(DroppedClaim(claim=claim, reason="cites no evidence"))
            continue
        unknown = tuple(c for c in cited if c not in evidence)
        if unknown:
            reason = "cites evidence no tool returned: " + ", ".join(unknown)
            dropped.append(DroppedClaim(claim=claim, reason=reason, unknown_citations=unknown))
            continue
        service = (draft.service or "").strip().lower() or default_service
        findings.append(
            Finding(
                step_id=step_id,
                claim=claim,
                service=service,
                category=_category(draft.category),
                confidence=draft.confidence,
                evidence=tuple(evidence[c] for c in cited),
            )
        )
    return Grounded(findings=tuple(findings), dropped=tuple(dropped))
