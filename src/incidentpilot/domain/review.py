"""Review: the critic's rules and the final root-cause report (IP-15, ADR-0016).

The critic checks every finding twice before it reaches the report:

1. Deterministically (``check_citations``): every piece of evidence the finding cites must be
   in the run's evidence store, unchanged. A finding that fails this is rejected at once; a
   model is never asked about evidence that does not exist.
2. With a model acting as a strict judge (``Critique``): does the cited evidence actually show
   what the claim says? ``supported`` keeps the claim, ``partial`` keeps it with its confidence
   halved, ``unsupported`` sends it for one more targeted investigation, and if it is still
   unsupported after that, it is rejected.

Evidence precision (the share of a report's evidence that supports its claims) is what this
protects. Everything here is pure: no I/O, no clock, no randomness.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, JsonValue, computed_field

from incidentpilot.domain.causal import Assessment, assess, insufficient
from incidentpilot.domain.confidence import Certainty, calibrate
from incidentpilot.domain.findings import CausalRole, Evidence, Finding, RootCauseCategory
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.plain import PlainSummary, explain
from incidentpilot.domain.ranking import (
    RankedCandidate,
    RankingContext,
    can_name_cause,
    is_backed,
    rank,
)
from incidentpilot.domain.recurrence import Precedent, Recurrence, compare
from incidentpilot.domain.telemetry import read

CRITIC_ACTION = "critic"
"""Step action of the critic (both rounds)."""

MAX_FOLLOW_UPS = 3
"""Most follow-up investigation steps one review may add."""

PARTIAL_CONFIDENCE_FACTOR = 0.5
"""A partly supported claim keeps this share of its confidence."""

TIMELINE_LIMIT = 20

RECONCILE_SUPPORT = 0.7
"""The telemetry must back its own category this strongly to correct a claim's (ADR-0043)."""

FIX_CERTAINTY = frozenset({Certainty.HIGH, Certainty.MEDIUM})
"""A patch is only proposed for a cause of high or medium certainty (ADR-0043); a person
still approves it after the sandbox has run the tests."""
GUIDANCE_CERTAINTY = frozenset({Certainty.HIGH, Certainty.MEDIUM})

REVIEW_TIMEOUT_S = 240.0
"""A long review takes several calls, spaced out by the model's per-minute token limit."""


class Verdict(StrEnum):
    """What the judge decided about one claim."""

    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"


def _ask_for_a_role(schema: dict[str, Any]) -> None:
    """Models skip fields that may be null or missing, so the schema they get allows neither."""
    roles = [role.value for role in CausalRole]
    schema["properties"]["role"] = {"type": "string", "enum": roles}
    schema["required"] = [*schema.get("required", []), "role"]


class ClaimVerdict(BaseModel):
    """The judge's decision on one claim, as the model returns it."""

    model_config = ConfigDict(frozen=True, json_schema_extra=_ask_for_a_role)

    role: CausalRole | None = None
    """None when the model left it out, although the schema it is sent requires it."""
    claim_id: int = Field(description="The id of the claim being judged.")
    verdict: Verdict = Field(description="supported, partial or unsupported.")
    reason: str = Field(default="", description="One sentence: what the evidence does show.")
    citations: list[str] = Field(
        default_factory=list,
        description="Evidence ids that support the claim (only ids from that claim's list).",
    )
    contradicted_by: list[str] = Field(
        default_factory=list,
        description="Evidence ids that speak against the claim (only ids from its list).",
    )


class Critique(BaseModel):
    """What the critic's model returns: one verdict per claim."""

    model_config = ConfigDict(frozen=True)

    verdicts: list[ClaimVerdict] = Field(default_factory=list)


class RejectedClaim(BaseModel):
    """A claim kept out of the report, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    claim: str
    reason: str
    service: str | None = None


class PendingClaim(BaseModel):
    """A finding the judge found unsupported, waiting for its follow-up investigation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    finding: Finding
    reason: str
    follow_up: str
    """Id of the follow-up step that looks for more evidence."""


class Review(BaseModel):
    """Where a review stands between the critic's two rounds. Kept in the step's output."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verified: tuple[Finding, ...] = ()
    pending: tuple[PendingClaim, ...] = ()
    rejected: tuple[RejectedClaim, ...] = ()


class TimelineEntry(BaseModel):
    """One piece of supporting evidence, in time order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    source: str
    summary: str
    evidence_id: str | None = None


class RootCauseReport(BaseModel):
    """The final report: only claims that survived review, and the ones that did not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root_cause: str | None = Field(description="The best supported claim, or None.")
    service: str | None = None
    category: RootCauseCategory | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: tuple[Evidence, ...] = ()
    """Evidence behind the root cause."""
    findings: tuple[Finding, ...] = ()
    """Every verified finding in causal order. A named cause is always first."""
    rejected_claims: tuple[RejectedClaim, ...] = ()
    timeline: tuple[TimelineEntry, ...] = ()
    ranking: tuple[RankedCandidate, ...] = ()
    """Every verified finding's score and the signals behind it, best first (ADR-0028)."""
    certainty: Certainty | None = None
    """How far to trust the named cause (ADR-0043). None in reports from before it existed."""
    model_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    """What the model itself said about the top claim; ``confidence`` is the calibrated one."""
    confidence_reasons: tuple[str, ...] = ()
    insufficient_reasons: tuple[str, ...] = ()
    """Why no cause is named, when none is."""
    telemetry: Assessment | None = None
    """What the metrics, logs and commits show on their own, without a model (ADR-0043)."""
    adjustments: tuple[str, ...] = ()
    """Changes made to the model's claims because the telemetry showed otherwise."""
    recurrence: Recurrence | None = None
    """How the cause compares with the past incidents the planner found (ADR-0045)."""
    plain: PlainSummary | None = None
    """What happened, what to do and how sure, in plain words (ADR-0045)."""

    @property
    def verified(self) -> bool:
        """True when the report names a root cause."""
        return self.root_cause is not None

    @property
    def may_propose_fix(self) -> bool:
        """Only a highly certain code-change cause, backed by a commit, gets a patch.

        A wrong patch costs more than no patch: it points the on-call engineer at the wrong
        place and can be merged under pressure. So a low certainty, a cause the telemetry calls
        a symptom or clearly places elsewhere, or a code-change claim with no commit behind it,
        gets none.
        """
        if not self.verified or self.category is not RootCauseCategory.CODE_CHANGE:
            return False
        if self.certainty is not None and self.certainty not in FIX_CERTAINTY:
            return False
        if self.telemetry is not None:
            if self.telemetry.is_symptom(self.service):
                return False
            lead = self.telemetry.top
            if (
                self.telemetry.decisive
                and lead is not None
                and not self.telemetry.agrees(self.service, self.category)
            ):
                return False
        return any(e.source == "git" for e in self.evidence)

    @property
    def configuration_guidance(self) -> str | None:
        """Configuration lives outside the editable source workspace."""
        if not self.verified or self.category is not RootCauseCategory.CONFIG:
            return None
        if self.certainty is not None and self.certainty not in GUIDANCE_CERTAINTY:
            return None
        return (
            "Compare the affected service's configuration with its last healthy revision. "
            "Validate the changed keys and restore the last known good values through "
            "the deployment system. Check error rate and latency before closing the incident. "
            "This is operator guidance. No configuration was changed or sandbox-tested."
        )

    def to_json(self) -> dict[str, JsonValue]:
        """The report as plain JSON, for a step output or an API response."""
        data: dict[str, JsonValue] = self.model_dump(mode="json")
        return data

    def to_markdown(self) -> str:
        """The report as Markdown, for a person (or a ticket)."""
        lines = ["# Root cause report", ""]
        if self.plain is not None:
            lines += [
                "## In short",
                "",
                f"- **What happened:** {self.plain.what_happened}",
                f"- **What to do:** {self.plain.what_to_do}",
                f"- **How sure:** {self.plain.how_sure}",
            ]
            if self.plain.seen_before:
                lines.append(f"- **Seen before:** {self.plain.seen_before}")
            lines.append("")
        if self.root_cause is None and self.findings:
            lines += ["Insufficient evidence to identify the root cause.", ""]
            lines += [f"- {r}" for r in self.insufficient_reasons]
            if self.insufficient_reasons:
                lines.append("")
        elif self.root_cause is None:
            lines += ["No claim survived review, so no root cause is named.", ""]
        else:
            category = self.category.value if self.category is not None else "unknown"
            certainty = f" ({self.certainty.value} certainty)" if self.certainty else ""
            lines += [
                f"**Root cause:** {self.root_cause}",
                "",
                f"- Service: {self.service or 'unknown'}",
                f"- Category: {category}",
                f"- Confidence: {self.confidence:.2f}{certainty}",
            ]
            lines += [f"  - {r}" for r in self.confidence_reasons]
            lines += ["", "## Supporting evidence", ""]
            lines += [_evidence_line(e) for e in self.evidence]
            lines.append("")
        if self.configuration_guidance:
            lines += ["## Configuration recovery", "", self.configuration_guidance, ""]
        others = self.findings[1:] if self.root_cause else self.findings
        if others:
            lines += ["## Other verified findings", ""]
            lines += [f"- {f.claim} (confidence {f.confidence:.2f})" for f in others]
            lines.append("")
        if self.telemetry is not None and (self.telemetry.hypotheses or self.telemetry.notes):
            lines += ["## What the metrics and logs show", ""]
            lines += [
                f"- {h.service}, {h.category.value} (support {h.support:.2f}): {h.reason}"
                for h in self.telemetry.hypotheses
            ]
            lines += [f"- {note}" for note in self.telemetry.notes]
            lines.append("")
        if self.adjustments:
            lines += ["## Corrections from the telemetry", ""]
            lines += [f"- {a}" for a in self.adjustments]
            lines.append("")
        if self.ranking:
            lines += ["## Why this ranking", ""]
            lines += [
                f"- {c.claim} (score {c.score:.2f}): " + "; ".join(c.signals) for c in self.ranking
            ]
            lines.append("")
        if self.timeline:
            lines += ["## Timeline", ""]
            lines += [
                f"- {t.at.isoformat()} [{t.source}]"
                + (f" `{t.evidence_id}`" if t.evidence_id else "")
                + f" {t.summary}"
                for t in self.timeline
            ]
            lines.append("")
        lines += ["## Rejected claims", ""]
        if self.rejected_claims:
            lines += [f"- {r.claim} (rejected: {r.reason})" for r in self.rejected_claims]
        else:
            lines.append("None.")
        return "\n".join(lines) + "\n"


def _evidence_line(evidence: Evidence) -> str:
    cite = f" `{evidence.id}`" if evidence.id else ""
    return f"- [{evidence.source}]{cite} {evidence.summary}"


def check_citations(finding: Finding, store: Mapping[str, Evidence]) -> str | None:
    """Why the finding's citations do not hold up, or None when every one is in the store.

    Each cited item must have a citation id, the id must be in the run's evidence store, and
    the stored item must be the same observation (so an edited excerpt is caught too).
    """
    for item in finding.evidence:
        if item.id is None:
            return "cites evidence that has no citation id"
        stored = store.get(item.id)
        if stored is None:
            return f"cites evidence {item.id} that is not in the run's evidence store"
        if stored != item:
            return f"cites evidence {item.id} that differs from the stored observation"
    return None


def apply_verdict(
    finding: Finding, verdict: ClaimVerdict | None, store: Mapping[str, Evidence]
) -> Finding | None:
    """The finding as kept after a supported or partial verdict, or None otherwise.

    Extra evidence the judge cites is added when it is in the store; a partial verdict halves
    the confidence. A claim the judge gave no role is uncertain: it cannot be named as the cause.
    """
    if verdict is None or verdict.verdict is Verdict.UNSUPPORTED:
        return None
    known = {e.id for e in finding.evidence}
    extra = tuple(
        store[c] for c in dict.fromkeys(verdict.citations) if c in store and c not in known
    )
    confidence = finding.confidence
    if verdict.verdict is Verdict.PARTIAL:
        confidence = round(confidence * PARTIAL_CONFIDENCE_FACTOR, 4)
    return finding.model_copy(
        update={
            "confidence": confidence,
            "evidence": (*finding.evidence, *extra),
            "role": CausalRole.UNCERTAIN
            if verdict.verdict is Verdict.PARTIAL or verdict.role is None
            else verdict.role,
            "contradicted_by": tuple(dict.fromkeys(verdict.contradicted_by)),
        }
    )


def verdicts_by_claim(critique: Critique, count: int) -> dict[int, ClaimVerdict]:
    """The first verdict for each claim id in ``range(count)``; others are ignored."""
    found: dict[int, ClaimVerdict] = {}
    for verdict in critique.verdicts:
        if 0 <= verdict.claim_id < count and verdict.claim_id not in found:
            found[verdict.claim_id] = verdict
    return found


RANKING_INPUT = "ranking"
"""The critic step's input with the run's ``RankingContext``."""


PAST_INPUT = "past_incidents"
"""The critic step's input with the past incidents the planner found (ADR-0045)."""

CARRIED_INPUTS = (RANKING_INPUT, PAST_INPUT)
"""Inputs every round of the critic keeps: the incident's facts and its precedents."""


def review_step(
    step_id: str,
    depends_on: Iterable[str],
    context: RankingContext | None = None,
    past: Iterable[Precedent] = (),
) -> Step:
    """The critic's first round: a join step after every investigation step."""
    inputs: dict[str, JsonValue] = {"round": 1}
    if context is not None:
        inputs[RANKING_INPUT] = context.model_dump(mode="json")
    precedents = [p.model_dump(mode="json") for p in past]
    if precedents:
        inputs[PAST_INPUT] = list(precedents)
    return Step(
        id=step_id,
        action=CRITIC_ACTION,
        depends_on=frozenset(depends_on),
        inputs=inputs,
        join=True,
        timeout_s=REVIEW_TIMEOUT_S,
    )


def with_review(
    graph: TaskGraph, context: RankingContext | None = None, past: Iterable[Precedent] = ()
) -> TaskGraph:
    """The graph plus a critic step that reviews everything the other steps find."""
    step_id = "critic"
    n = 1
    while step_id in graph.ids:
        n += 1
        step_id = f"critic-{n}"
    return graph.extended((review_step(step_id, graph.ids, context, past),))


def _follow_up_id(critic_id: str, n: int) -> str:
    return f"{critic_id[:56]}-f{n}"


def recheck_id(critic_id: str) -> str:
    return f"{critic_id[:56]}-recheck"


def plan_follow_ups(
    critic: Step,
    unsupported: Sequence[tuple[Finding, str]],
    origins: Mapping[str, Step],
) -> tuple[tuple[PendingClaim, ...], tuple[RejectedClaim, ...], tuple[Step, ...]]:
    """One targeted follow-up step per investigation step with unsupported claims.

    At most ``MAX_FOLLOW_UPS`` follow-ups; claims past that, or whose step is unknown, are
    rejected now. Returns the pending claims, the rejected ones and the steps to add (the
    follow-ups and one recheck step, a join step after them all).
    """
    by_origin: dict[str, list[tuple[Finding, str]]] = {}
    for finding, reason in unsupported:
        by_origin.setdefault(finding.step_id, []).append((finding, reason))
    pending: list[PendingClaim] = []
    rejected: list[RejectedClaim] = []
    steps: list[Step] = []
    for origin_id, claims in by_origin.items():
        origin = origins.get(origin_id)
        if origin is None or len(steps) >= MAX_FOLLOW_UPS:
            why = "no follow-up investigation was possible"
            rejected += [
                RejectedClaim(
                    step_id=f.step_id, claim=f.claim, reason=f"{r}; {why}", service=f.service
                )
                for f, r in claims
            ]
            continue
        follow_id = _follow_up_id(critic.id, len(steps) + 1)
        claims_text = " ".join(f"({i}) {f.claim}" for i, (f, _) in enumerate(claims, start=1))
        steps.append(
            Step(
                id=follow_id,
                action=origin.action,
                depends_on=frozenset({critic.id}),
                inputs={
                    **origin.inputs,
                    "question": "Find evidence that confirms or contradicts these claims: "
                    + claims_text,
                    "follow_up_of": origin_id,
                },
                timeout_s=origin.timeout_s,
                max_attempts=origin.max_attempts,
            )
        )
        pending += [PendingClaim(finding=f, reason=r, follow_up=follow_id) for f, r in claims]
    if steps:
        steps.append(
            Step(
                id=recheck_id(critic.id),
                action=CRITIC_ACTION,
                depends_on=frozenset({critic.id, *(s.id for s in steps)}),
                inputs={
                    "round": 2,
                    "review_of": critic.id,
                    **{k: v for k, v in critic.inputs.items() if k in CARRIED_INPUTS},
                },
                join=True,
                timeout_s=critic.timeout_s,
            )
        )
    return tuple(pending), tuple(rejected), tuple(steps)


class EvidenceQuality(BaseModel):
    """How much of the evidence a run's findings cited holds up (IP-19, ADR-0021).

    ``cited`` counts the distinct evidence ids any finding of the run cited, kept or not.
    ``supported`` counts those that are in the run's evidence store *and* back a claim the
    critic kept. Before the critic has run, ``supported`` only checks the store.
    ``precision`` is worked out from the counts, so a serialised copy reads back unchanged.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    cited: int = Field(default=0, ge=0)
    supported: int = Field(default=0, ge=0)
    reviewed: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def precision(self) -> float | None:
        """supported / cited, or None when nothing was cited."""
        return self.supported / self.cited if self.cited else None


def evidence_quality(
    findings: Iterable[Finding],
    store: Mapping[str, Evidence],
    report: RootCauseReport | None,
) -> EvidenceQuality:
    """Evidence precision of a run: the share of cited ids that exist and the critic kept."""
    cited = {item.id for f in findings for item in f.evidence if item.id is not None}
    if report is None:
        kept = cited
    else:
        kept = {item.id for f in report.findings for item in f.evidence if item.id is not None}
    supported = {i for i in cited if i in store and i in kept}
    return EvidenceQuality(cited=len(cited), supported=len(supported), reviewed=report is not None)


def reconcile(
    findings: Iterable[Finding], assessment: Assessment | None
) -> tuple[list[Finding], list[str]]:
    """Correct a claim's category where the telemetry clearly shows another kind of fault.

    The service is right more often than the category: a model that sees inventory's latency
    rise calls it an application fault even when inventory's database queries are what slowed
    down. Where the metrics back one category for the claim's own service at
    ``RECONCILE_SUPPORT`` or more, the claim keeps its words and evidence and takes that
    category, and the report says so.
    """
    kept: list[Finding] = []
    notes: list[str] = []
    for finding in findings:
        hypothesis = assessment.for_service(finding.service) if assessment else None
        if (
            hypothesis is not None
            and hypothesis.support >= RECONCILE_SUPPORT
            and finding.category is not hypothesis.category
        ):
            before = finding.category.value if finding.category else "no category"
            notes.append(
                f"{finding.claim!r}: category {before} -> {hypothesis.category.value}, "
                f"because {hypothesis.reason}"
            )
            finding = finding.model_copy(update={"category": hypothesis.category})
        kept.append(finding)
    return kept, notes


def assess_evidence(
    evidence: Iterable[Evidence], context: RankingContext | None
) -> Assessment | None:
    """What the run's metrics, logs and commits show on their own, or None without them."""
    if context is None:
        return None
    telemetry = read(evidence, context.alert_start)
    if not telemetry.signals:
        return None
    return assess(telemetry, context.alert_name, context.alert_service, context.dependencies)


def build_report(
    verified: Iterable[Finding],
    rejected: Iterable[RejectedClaim],
    context: RankingContext | None = None,
    evidence: Iterable[Evidence] = (),
    past: Iterable[Precedent] = (),
) -> RootCauseReport:
    """The final report from the verified findings and the rejected claims.

    Findings are ranked by causal evidence (``domain.ranking``, ADR-0028), checked against what
    the run's own telemetry shows (``domain.causal``, ADR-0043) and given a calibrated
    confidence (``domain.confidence``). The top one is the root cause only if it is
    uncontradicted, eligible for that role and backed by enough evidence; otherwise the report
    keeps the evidence, names no cause and says what is missing.
    """
    assessment = assess_evidence(evidence, context)
    findings, adjustments = reconcile(verified, assessment)
    ranked, scores = rank(findings, context, assessment)
    rejected_claims = tuple(rejected)
    precedents = tuple(past)
    if not ranked:
        reason = insufficient(assessment, context.alert_service) if assessment and context else None
        missing: tuple[str, ...] = (reason,) if reason else ()
        return RootCauseReport(
            root_cause=None,
            rejected_claims=rejected_claims,
            certainty=Certainty.INSUFFICIENT,
            insufficient_reasons=missing,
            telemetry=assessment,
            plain=explain(None, None, Certainty.INSUFFICIENT, insufficient=missing),
        )
    calibration = calibrate(list(zip(ranked, scores, strict=True)), assessment)
    reasons: list[str] = []
    if not (can_name_cause(ranked[0]) or is_backed(ranked[0], assessment)):
        reasons.append("the best-ranked claim is disputed or the critic was unsure of its role")
    if assessment is not None and context is not None:
        thin = insufficient(assessment, context.alert_service)
        if thin and not assessment.agrees(ranked[0].service, ranked[0].category):
            reasons.append(thin)
    if calibration.certainty is Certainty.INSUFFICIENT:
        reasons.append("the evidence behind the best claim is too weak to name it")
    top = None if reasons else ranked[0]
    seen: dict[str, Evidence] = {}
    for finding in ranked:
        for item in finding.evidence:
            seen.setdefault(item.id or f"{item.source}:{item.query}:{item.summary}", item)
    timeline = sorted(seen.values(), key=lambda e: (e.observed_at, e.source, e.summary))
    certainty = calibration.certainty if top else Certainty.INSUFFICIENT
    recurrence = compare(top.service, top.category, precedents) if top and precedents else None
    seen_before = recurrence.sentence(top.service) if recurrence is not None and top else None
    why = tuple(dict.fromkeys(reasons))
    return RootCauseReport(
        root_cause=top.claim if top else None,
        service=top.service if top else None,
        category=top.category if top else None,
        confidence=calibration.confidence if top else 0.0,
        evidence=top.evidence if top else (),
        findings=tuple(ranked),
        rejected_claims=rejected_claims,
        ranking=tuple(scores),
        timeline=tuple(
            TimelineEntry(at=e.observed_at, source=e.source, summary=e.summary, evidence_id=e.id)
            for e in timeline[:TIMELINE_LIMIT]
        ),
        certainty=certainty,
        model_confidence=ranked[0].confidence,
        confidence_reasons=calibration.reasons,
        insufficient_reasons=why,
        telemetry=assessment,
        adjustments=tuple(adjustments),
        recurrence=recurrence,
        plain=explain(
            top.service if top else None,
            top.category if top else None,
            certainty,
            insufficient=why,
            seen_before=seen_before,
        ),
    )


__all__ = [
    "CRITIC_ACTION",
    "PAST_INPUT",
    "ClaimVerdict",
    "Critique",
    "EvidenceQuality",
    "PendingClaim",
    "RejectedClaim",
    "Review",
    "RootCauseReport",
    "TimelineEntry",
    "Verdict",
    "apply_verdict",
    "assess_evidence",
    "build_report",
    "check_citations",
    "evidence_quality",
    "plan_follow_ups",
    "recheck_id",
    "reconcile",
    "review_step",
    "verdicts_by_claim",
    "with_review",
]
