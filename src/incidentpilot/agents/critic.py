"""CriticAgent: reviews every finding before it reaches the report (IP-15, ADR-0016).

The critic runs twice at most, as two join steps of the run's graph:

- Round 1 (step ``critic``) runs after every investigation step has finished. It rejects any
  finding whose citations are not in the run's evidence store (no model call), asks the model
  to judge the rest with a strict rubric, and for the unsupported ones adds one targeted
  follow-up investigation per original step, plus a round-2 step, to the running graph.
- Round 2 (step ``critic-recheck``) judges the pending claims again with what the follow-ups
  found, plus any new claims the follow-ups made. Whatever is still unsupported is rejected;
  round 2 never adds more steps.

The last round writes the final ``RootCauseReport`` into its output under ``report``.

With the ``parallel_early_exit`` optimization a third kind of round can run first: the early
critic (``critic-early``, ADR-0032) reviews only the alerting service's steps, adds no
follow-ups, and when it confirms a cause above its threshold writes the report and cancels the
other steps, final critic included. Otherwise it writes no report and the run goes on.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import ClassVar

from pydantic import JsonValue, ValidationError

from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.quoting import quote_untrusted
from incidentpilot.domain.early_exit import EarlyExit, confirms, early_exit_of
from incidentpilot.domain.events import ClaimRejected
from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.fix import FIX_ACTION, fix_step_id, is_fixable
from incidentpilot.domain.graph import Step
from incidentpilot.domain.llm import LLMRequest, LLMTask, Message
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import (
    CRITIC_ACTION,
    RANKING_INPUT,
    ClaimVerdict,
    Critique,
    RejectedClaim,
    Review,
    RootCauseReport,
    Verdict,
    apply_verdict,
    build_report,
    check_citations,
    plan_follow_ups,
    verdicts_by_claim,
)
from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext
from incidentpilot.orchestrator.llm import BudgetedLLMClient
from incidentpilot.orchestrator.tracing import agent_span

logger = logging.getLogger(__name__)

PROMPT_NAME = "critic"


class CriticAgent:
    """The step handler for ``critic`` steps (both rounds)."""

    action: ClassVar[str] = CRITIC_ACTION

    def __init__(
        self, deps: AgentDeps, *, max_evidence_per_claim: int = 8, propose_fix: bool = False
    ) -> None:
        if max_evidence_per_claim < 1:
            msg = "max_evidence_per_claim must be at least 1"
            raise ValueError(msg)
        self.deps = deps
        self.max_evidence_per_claim = max_evidence_per_claim
        self.propose_fix = propose_fix
        """Add a fix step (IP-16) after the final round when the root cause is a code change."""

    async def __call__(self, ctx: StepContext) -> StepResult:
        with agent_span("critic") as span:
            span.set_attribute("incidentpilot.prompt", self._prompt_ref())
            return await self._review(ctx)

    async def _review(self, ctx: StepContext) -> StepResult:
        store = dict(ctx.upstream_evidence)
        if ctx.step.inputs.get("round", 1) == 2:
            return await self._recheck(ctx, store)
        early = early_exit_of(ctx.step)
        if early is not None:
            return await self._early(ctx, store, early)
        return await self._first(ctx, store)

    async def _early(
        self, ctx: StepContext, store: dict[str, Evidence], plan: EarlyExit
    ) -> StepResult:
        """One review of the alerting service's findings, with no follow-ups. Settled: the
        report, a fix step if one fits, and the cancellations. Not settled: a summary only."""
        findings = [f for dep in sorted(ctx.upstream_findings) for f in ctx.upstream_findings[dep]]
        cited, rejected = await self._check(ctx, findings, store)
        verdicts = await self._judge(ctx, [(f, f.evidence) for f in cited])
        verified: list[Finding] = []
        for finding, verdict in zip(cited, verdicts, strict=True):
            kept = apply_verdict(finding, verdict, store)
            if kept is None:
                rejected.append(_rejected(finding, _why(verdict)))
            else:
                verified.append(kept)
        review = Review(verified=tuple(verified), rejected=tuple(rejected))
        report = build_report(verified, rejected, _ranking(ctx))
        settled = confirms(report.confidence, report.verified, plan)
        output: dict[str, JsonValue] = {
            "summary": _summary(review, len(findings))
            + (
                f" Cause confirmed at {report.confidence:.2f}; the other steps are not needed."
                if settled
                else f" No cause at {plan.threshold:.2f} or above yet; the run goes on."
            ),
            "prompt": self._prompt_ref(),
            "review": review.model_dump(mode="json"),
            "early_exit": settled,
        }
        if not settled:
            return StepResult(output=output, evidence=tuple(store.values()))
        output["report"] = report.to_json()
        return StepResult(
            output=output,
            evidence=tuple(store.values()),
            new_steps=self._fix_step(ctx, report),
            cancel=frozenset(plan.cancel),
        )

    async def _first(self, ctx: StepContext, store: dict[str, Evidence]) -> StepResult:
        findings = [f for dep in sorted(ctx.upstream_findings) for f in ctx.upstream_findings[dep]]
        cited, rejected = await self._check(ctx, findings, store)
        verdicts = await self._judge(ctx, [(f, f.evidence) for f in cited])
        verified: list[Finding] = []
        unsupported: list[tuple[Finding, str]] = []
        for finding, verdict in zip(cited, verdicts, strict=True):
            kept = apply_verdict(finding, verdict, store)
            if kept is None:
                unsupported.append((finding, _why(verdict)))
            else:
                verified.append(kept)
        pending, given_up, new_steps = plan_follow_ups(ctx.step, unsupported, ctx.upstream_steps)
        rejected += list(given_up)
        await self._announce(ctx, given_up)
        review = Review(verified=tuple(verified), pending=pending, rejected=tuple(rejected))
        output: dict[str, JsonValue] = {
            "summary": _summary(review, len(findings)),
            "prompt": self._prompt_ref(),
            "review": review.model_dump(mode="json"),
            "follow_ups": [s.id for s in new_steps if s.action != CRITIC_ACTION],
        }
        if not pending:
            report = build_report(verified, rejected, _ranking(ctx))
            output["report"] = report.to_json()
            new_steps += self._fix_step(ctx, report)
        return StepResult(output=output, evidence=tuple(store.values()), new_steps=new_steps)

    async def _recheck(self, ctx: StepContext, store: dict[str, Evidence]) -> StepResult:
        review = _earlier_review(ctx)
        extra: dict[str, list[Evidence]] = {}
        new_findings: list[Finding] = []
        for pending in review.pending:
            found = ctx.upstream_findings.get(pending.follow_up, ())
            extra.setdefault(pending.follow_up, [e for f in found for e in f.evidence])
        for follow_up in extra:
            new_findings += ctx.upstream_findings.get(follow_up, ())
        cited_new, rejected = await self._check(ctx, new_findings, store)
        rejected = [*review.rejected, *rejected]
        to_judge: list[tuple[Finding, tuple[Evidence, ...]]] = []
        nothing_new: list[RejectedClaim] = []
        for pending in review.pending:
            more = tuple(e for e in extra[pending.follow_up] if e not in pending.finding.evidence)
            if not more:
                nothing_new.append(
                    _rejected(pending.finding, f"{pending.reason}; the follow-up found no more")
                )
                continue
            to_judge.append((pending.finding, (*pending.finding.evidence, *more)))
        judge_new = [(f, f.evidence) for f in cited_new]
        verdicts = await self._judge(ctx, [*to_judge, *judge_new])
        verified = list(review.verified)
        still: list[RejectedClaim] = list(nothing_new)
        for (finding, _), verdict in zip([*to_judge, *judge_new], verdicts, strict=True):
            kept = apply_verdict(finding, verdict, store)
            if kept is not None:
                verified.append(kept)
            else:
                still.append(_rejected(finding, f"still unsupported: {_why(verdict)}"))
        await self._announce(ctx, still)
        rejected += still
        final = Review(verified=tuple(verified), rejected=tuple(rejected))
        report = build_report(verified, rejected, _ranking(ctx))
        return StepResult(
            output={
                "summary": _summary(final, len(review.verified) + len(to_judge) + len(judge_new)),
                "prompt": self._prompt_ref(),
                "review": final.model_dump(mode="json"),
                "report": report.to_json(),
            },
            new_steps=self._fix_step(ctx, report),
        )

    def _fix_step(self, ctx: StepContext, report: RootCauseReport) -> tuple[Step, ...]:
        """The fix step, when fixes are on and the verified root cause is a code change."""
        if not self.propose_fix or report.service is None or not is_fixable(report.category):
            return ()
        step = Step(
            id=fix_step_id(ctx.step.id),
            action=FIX_ACTION,
            depends_on=frozenset({ctx.step.id}),
            inputs={"report_of": ctx.step.id},
        )
        return (step,)

    async def _check(
        self, ctx: StepContext, findings: Sequence[Finding], store: Mapping[str, Evidence]
    ) -> tuple[list[Finding], list[RejectedClaim]]:
        """Split findings into those whose citations hold up and those rejected outright."""
        cited: list[Finding] = []
        rejected: list[RejectedClaim] = []
        for finding in findings:
            problem = check_citations(finding, store)
            if problem is None:
                cited.append(finding)
            else:
                rejected.append(_rejected(finding, problem))
        await self._announce(ctx, rejected)
        return cited, rejected

    async def _judge(
        self, ctx: StepContext, items: Sequence[tuple[Finding, tuple[Evidence, ...]]]
    ) -> list[ClaimVerdict | None]:
        """One model call that judges every item; None where the model gave no verdict."""
        if not items:
            return []
        prompt = self.deps.prompts.get(PROMPT_NAME, self.deps.prompt_versions.get(PROMPT_NAME))
        request = LLMRequest(
            task=LLMTask.CRITIQUE,
            messages=(
                Message(role="system", content=prompt.render()),
                Message(role="user", content=self._describe(ctx, items)),
            ),
            schema=Critique,
            temperature=0.0,
            prompt=prompt.ref,
        )
        response = await BudgetedLLMClient(self.deps.llm, ctx.budget).complete(request)
        found = verdicts_by_claim(response.value, len(items))
        for i, verdict in found.items():
            visible = {e.id for e in items[i][1][: self.max_evidence_per_claim]}
            if any(cid not in visible for cid in verdict.citations):
                found[i] = ClaimVerdict(
                    claim_id=i,
                    verdict=Verdict.UNSUPPORTED,
                    reason="critic cited evidence outside this claim",
                )
            elif verdict.contradicted_by:
                # A contradiction counts against a claim, so keep only ids it was shown.
                kept = [cid for cid in verdict.contradicted_by if cid in visible]
                found[i] = verdict.model_copy(update={"contradicted_by": kept})
        return [found.get(i) for i in range(len(items))]

    def _describe(
        self, ctx: StepContext, items: Sequence[tuple[Finding, tuple[Evidence, ...]]]
    ) -> str:
        alert = next(
            (s.inputs["alert"] for s in ctx.upstream_steps.values() if "alert" in s.inputs), None
        )
        claims = [
            {
                "claim_id": i,
                "claim": finding.claim,
                "service": finding.service,
                "category": finding.category,
                "evidence": [
                    {
                        "id": e.id,
                        "source": e.source,
                        "query": e.query,
                        "observed_at": e.observed_at.isoformat(),
                        "summary": e.summary,
                    }
                    for e in evidence[: self.max_evidence_per_claim]
                ],
            }
            for i, (finding, evidence) in enumerate(items)
        ]
        return quote_untrusted(json.dumps({"alert": alert, "claims": claims}))

    def _prompt_ref(self) -> str:
        return self.deps.prompts.get(PROMPT_NAME, self.deps.prompt_versions.get(PROMPT_NAME)).ref

    async def _announce(self, ctx: StepContext, rejected: Sequence[RejectedClaim]) -> None:
        for item in rejected:
            logger.info("step %s: rejected claim %r: %s", ctx.step.id, item.claim, item.reason)
            try:
                await self.deps.events.publish(
                    ClaimRejected(
                        run_id=ctx.run_id,
                        at=self.deps.clock.now(),
                        step_id=ctx.step.id,
                        claim=item.claim,
                        reason=item.reason,
                    )
                )
            except Exception:
                logger.exception("event sink failed on claim_rejected")


def _earlier_review(ctx: StepContext) -> Review:
    review_of = ctx.step.inputs.get("review_of")
    output = ctx.upstream.get(review_of) if isinstance(review_of, str) else None
    try:
        return Review.model_validate(output.get("review") if output else None)
    except ValidationError as exc:
        msg = f"step {ctx.step.id!r} has no earlier review to recheck"
        raise NonRetryableStepError(msg) from exc


def _rejected(finding: Finding, reason: str) -> RejectedClaim:
    return RejectedClaim(
        step_id=finding.step_id, claim=finding.claim, reason=reason, service=finding.service
    )


def _why(verdict: ClaimVerdict | None) -> str:
    if verdict is None:
        return "the judge gave no verdict"
    return verdict.reason.strip() or "the judge found the evidence does not support it"


def _summary(review: Review, total: int) -> str:
    return (
        f"Reviewed {total} claim(s): {len(review.verified)} verified, "
        f"{len(review.pending)} sent for a follow-up, {len(review.rejected)} rejected."
    )


def _ranking(ctx: StepContext) -> RankingContext | None:
    """The incident facts the planner put on this critic step, if any (ADR-0028)."""
    raw = ctx.step.inputs.get(RANKING_INPUT)
    if not isinstance(raw, dict):
        return None
    try:
        return RankingContext.model_validate(raw)
    except ValidationError:
        logger.warning("step %s: unreadable ranking context, ranking without it", ctx.step.id)
        return None
