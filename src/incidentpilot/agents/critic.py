"""CriticAgent: reviews every finding before it reaches the report (IP-15, ADR-0016).

The critic runs twice at most, as two join steps of the run's graph:

- Round 1 (step ``critic``) runs after every investigation step has finished. It rejects any
  finding whose citations are not in the run's evidence store (no model call), asks the model
  to judge the rest with a strict rubric, and for the unsupported ones adds one targeted
  follow-up investigation per original step, plus a round-2 step, to the running graph.
  When the claims it verified already name a cause of high certainty that the run's metrics
  back (ADR-0043), it adds no follow-ups: the doubtful claims are rejected and the report is
  written at once (ADR-0044).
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
from incidentpilot.domain.confidence import Certainty
from incidentpilot.domain.early_exit import EarlyExit, confirms, early_exit_of
from incidentpilot.domain.events import ClaimRejected
from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.fix import FIX_ACTION, fix_step_id, is_fixable
from incidentpilot.domain.graph import Step
from incidentpilot.domain.llm import LLMError, LLMRequest, LLMTask, Message
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.recurrence import Precedent
from incidentpilot.domain.review import (
    CRITIC_ACTION,
    PAST_INPUT,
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

Claimed = tuple[Finding, tuple[Evidence, ...]]
"""A claim and the evidence shown for it."""

# One call must fit the smallest limit we run on, 8,000 tokens for the request and its reply
# together (Groq's base plan). JSON and logs take about 3 characters a token.
MAX_BATCH_CLAIMS = 6
MAX_BATCH_CHARS = 7_500
MAX_REPLY_TOKENS = 3_500
"""The reply includes the model's reasoning; 2,048 was not enough for eight claims."""
MAX_EVIDENCE_CHARS = 1_200
MAX_OTHER_CLAIMS = 12


def both_ends(text: str, limit: int) -> str:
    """Long text without its middle: a log line's start says where, a traceback's end says why."""
    if len(text) <= limit:
        return text
    half = (limit - 3) // 2
    return f"{text[:half]}...{text[-half:]}"


def _cited(items: Sequence[Claimed], batch: Sequence[int]) -> list[Evidence]:
    """The evidence behind these claims, each item once."""
    found: dict[str | None, Evidence] = {}
    for i in batch:
        for item in items[i][1]:
            found.setdefault(item.id, item)
    return list(found.values())


def batches(items: Sequence[Claimed]) -> list[list[int]]:
    """Indexes of the items, in order, in groups small enough for one call each."""
    groups: list[list[int]] = []
    for i in range(len(items)):
        if groups and len(groups[-1]) < MAX_BATCH_CLAIMS:
            grown = [*groups[-1], i]
            if _size(items, grown) <= MAX_BATCH_CHARS:
                groups[-1] = grown
                continue
        groups.append([i])
    return groups


def _size(items: Sequence[Claimed], batch: Sequence[int]) -> int:
    evidence = sum(
        min(len(e.summary), MAX_EVIDENCE_CHARS) + len(e.query) + 120 for e in _cited(items, batch)
    )
    return evidence + sum(len(items[i][0].claim) + 150 for i in batch)


def _too_much(error: LLMError) -> bool:
    """The model was reached but could not handle this much: a smaller request may work."""
    return any(attempt.outcome in ("bad_output", "rejected") for attempt in error.attempts)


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
        report = build_report(verified, rejected, _ranking(ctx), store.values(), _past(ctx))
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
        settled = build_report(verified, rejected, _ranking(ctx), store.values(), _past(ctx))
        if unsupported and settles_without_follow_ups(settled):
            # The metrics already confirm a verified cause, so another round of investigation
            # for the doubtful claims would only cost time and tokens (ADR-0044).
            why = (
                f"not followed up: {settled.service} ({_category_name(settled)}) is already "
                "confirmed by the metrics and the critic"
            )
            skipped = [_rejected(f, f"{reason}; {why}") for f, reason in unsupported]
            await self._announce(ctx, skipped)
            rejected += skipped
            unsupported = []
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
            report = build_report(verified, rejected, _ranking(ctx), store.values(), _past(ctx))
            output["report"] = report.to_json()
            new_steps += self._fix_step(ctx, report)
        return StepResult(output=output, evidence=tuple(store.values()), new_steps=new_steps)

    async def _recheck(self, ctx: StepContext, store: dict[str, Evidence]) -> StepResult:
        review = _earlier_review(ctx)
        # A follow-up can cover several claims. Validate it once, before using any of
        # its observations to reconsider a different claim.
        extra: dict[str, dict[str | None, Evidence]] = {}
        cited_new: list[Finding] = []
        rejected = list(review.rejected)
        for follow_up in dict.fromkeys(p.follow_up for p in review.pending):
            found = ctx.upstream_findings.get(follow_up, ())
            valid, invalid = await self._check(ctx, found, store)
            cited_new.extend(valid)
            rejected.extend(invalid)
            extra[follow_up] = {e.id: e for f in valid for e in f.evidence}

        to_judge: list[Claimed] = []
        nothing_new: list[RejectedClaim] = []
        for pending in review.pending:
            original = pending.finding.evidence
            known = {e.id for e in original}
            more = [e for cid, e in extra[pending.follow_up].items() if cid not in known]
            if not more:
                nothing_new.append(
                    _rejected(pending.finding, f"{pending.reason}; the follow-up found no more")
                )
                continue
            # Even when the original filled the prompt, show at least one new observation.
            keep = original[: self.max_evidence_per_claim - 1]
            to_judge.append((pending.finding, (*keep, *more)))
        judge_new = [(f, f.evidence) for f in cited_new]
        to_judge.extend(judge_new)
        verdicts = await self._judge(ctx, to_judge)
        verified = list(review.verified)
        still: list[RejectedClaim] = list(nothing_new)
        for (finding, _), verdict in zip(to_judge, verdicts, strict=True):
            kept = apply_verdict(finding, verdict, store)
            if kept is not None:
                verified.append(kept)
            else:
                still.append(_rejected(finding, f"still unsupported: {_why(verdict)}"))
        await self._announce(ctx, still)
        rejected += still
        final = Review(verified=tuple(verified), rejected=tuple(rejected))
        report = build_report(verified, rejected, _ranking(ctx), store.values(), _past(ctx))
        return StepResult(
            output={
                "summary": _summary(final, len(verified) + len(rejected)),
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
        if not report.may_propose_fix:
            logger.info(
                "step %s: no fix proposed: %s certainty or no commit behind the cause",
                ctx.step.id,
                report.certainty.value if report.certainty else "unknown",
            )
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
        """A verdict for every item, None where the model gave none. Large reviews take several
        calls, so each stays inside the model's request and reply limits."""
        shown = [(finding, evidence[: self.max_evidence_per_claim]) for finding, evidence in items]
        found: dict[int, ClaimVerdict] = {}
        failures: list[LLMError] = []
        for batch in batches(shown):
            found |= await self._judge_batch(ctx, shown, batch, failures)
        if failures and not found:
            raise failures[-1]
        return [found.get(i) for i in range(len(items))]

    async def _judge_batch(
        self,
        ctx: StepContext,
        items: Sequence[Claimed],
        batch: Sequence[int],
        failures: list[LLMError],
    ) -> dict[int, ClaimVerdict]:
        """Verdicts for the items at ``batch``. A batch the model cannot answer is halved."""
        try:
            return await self._ask(ctx, items, batch)
        except LLMError as exc:
            if not _too_much(exc):
                raise
            if len(batch) == 1:
                logger.warning("step %s: no verdict on claim %d: %s", ctx.step.id, batch[0], exc)
                failures.append(exc)
                return {}
        half = len(batch) // 2
        logger.info("step %s: a review of %d claims was too much", ctx.step.id, len(batch))
        first = await self._judge_batch(ctx, items, batch[:half], failures)
        return first | await self._judge_batch(ctx, items, batch[half:], failures)

    async def _ask(
        self, ctx: StepContext, items: Sequence[Claimed], batch: Sequence[int]
    ) -> dict[int, ClaimVerdict]:
        prompt = self.deps.prompts.get(PROMPT_NAME, self.deps.prompt_versions.get(PROMPT_NAME))
        request = LLMRequest(
            task=LLMTask.CRITIQUE,
            messages=(
                Message(role="system", content=prompt.render()),
                Message(role="user", content=self._describe(ctx, items, batch)),
            ),
            schema=Critique,
            temperature=0.0,
            max_tokens=MAX_REPLY_TOKENS,
            prompt=prompt.ref,
        )
        response = await BudgetedLLMClient(self.deps.llm, ctx.budget).complete(request)
        found = verdicts_by_claim(response.value, len(items))
        checked: dict[int, ClaimVerdict] = {}
        for i in batch:
            verdict = found.get(i)
            if verdict is None:
                continue
            visible = {e.id for e in items[i][1]}
            if any(cid not in visible for cid in verdict.citations):
                verdict = ClaimVerdict(
                    claim_id=i,
                    verdict=Verdict.UNSUPPORTED,
                    reason="critic cited evidence outside this claim",
                )
            elif verdict.contradicted_by:
                # A contradiction counts against a claim, so keep only ids it was shown.
                kept = [cid for cid in verdict.contradicted_by if cid in visible]
                verdict = verdict.model_copy(update={"contradicted_by": kept})
            checked[i] = verdict
        return checked

    def _describe(self, ctx: StepContext, items: Sequence[Claimed], batch: Sequence[int]) -> str:
        alert = next(
            (s.inputs["alert"] for s in ctx.upstream_steps.values() if "alert" in s.inputs), None
        )
        claims = [
            {
                "claim_id": i,
                "claim": items[i][0].claim,
                "service": items[i][0].service,
                "category": items[i][0].category,
                "evidence": [e.id for e in items[i][1]],
            }
            for i in batch
        ]
        evidence = [
            {
                "id": e.id,
                "source": e.source,
                "query": e.query,
                "observed_at": e.observed_at.isoformat(),
                "summary": both_ends(e.summary, MAX_EVIDENCE_CHARS),
            }
            for e in _cited(items, batch)
        ]
        data: dict[str, object] = {"alert": alert, "evidence": evidence, "claims": claims}
        others = [items[i][0].claim for i in range(len(items)) if i not in batch]
        if others:
            data["other_claims"] = [both_ends(claim, 160) for claim in others[:MAX_OTHER_CLAIMS]]
        return quote_untrusted(json.dumps(data))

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


def settles_without_follow_ups(report: RootCauseReport) -> bool:
    """A first-round report good enough that follow-ups cannot change the answer: a named cause
    of high certainty that the run's own telemetry backs (ADR-0043, ADR-0044)."""
    return (
        report.verified
        and report.certainty is Certainty.HIGH
        and report.telemetry is not None
        and report.telemetry.agrees(report.service, report.category) > 0
    )


def _category_name(report: RootCauseReport) -> str:
    return report.category.value if report.category is not None else "no category"


def _past(ctx: StepContext) -> list[Precedent]:
    """The past incidents the planner put on this critic step (ADR-0045); unreadable ones are
    left out, since they are only there to compare with."""
    raw = ctx.step.inputs.get(PAST_INPUT)
    if not isinstance(raw, list):
        return []
    found: list[Precedent] = []
    for item in raw:
        try:
            found.append(Precedent.model_validate(item))
        except ValidationError:
            logger.warning("step %s: unreadable past incident left out", ctx.step.id)
    return found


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
