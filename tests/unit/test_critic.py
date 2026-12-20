"""CriticAgent: deterministic citation checks, one judged follow-up, and the final report."""

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import InMemoryEventSink, InMemoryStateStore
from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.critic import CriticAgent
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import unquote
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.events import ClaimRejected
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.llm import (
    Attempt,
    LLMError,
    LLMRequest,
    LLMRequestError,
    LLMTask,
    LLMUnavailableError,
)
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import (
    RANKING_INPUT,
    Review,
    RootCauseReport,
    review_step,
    with_review,
)
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepStatus
from incidentpilot.orchestrator import DagScheduler, RetryPolicy
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext
from tests.support.tools import FakeTools

T0 = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)
ALERT: dict[str, JsonValue] = {"name": "HighErrorRate", "service": "payments"}


class FixedClock:
    def now(self) -> datetime:
        return T0 + timedelta(minutes=30)


def ev(cid: str, summary: str = "ERROR db timeout") -> Evidence:
    return Evidence(id=cid, source="loki", query=f"q-{cid}", summary=summary, observed_at=T0)


def finding(
    claim: str,
    *evidence: Evidence,
    step_id: str = "logs-payments",
    confidence: float = 0.8,
    category: RootCauseCategory | None = RootCauseCategory.DATABASE,
) -> Finding:
    return Finding(
        step_id=step_id,
        claim=claim,
        service="payments",
        category=category,
        confidence=confidence,
        evidence=evidence,
    )


def verdicts(*items: tuple[int, str]) -> dict[str, Any]:
    return {
        "verdicts": [
            {"claim_id": claim_id, "role": "cause", "verdict": verdict, "reason": "because"}
            for claim_id, verdict in items
        ]
    }


def make_deps(llm: FakeLLM, events: InMemoryEventSink | None = None) -> AgentDeps:
    return AgentDeps(
        tools=FakeTools(),
        llm=llm,
        prompts=PromptRegistry(),
        events=events if events is not None else InMemoryEventSink(),
        clock=FixedClock(),
    )


LOGS = Step(
    id="logs-payments",
    action="logs",
    inputs={"service": "payments", "question": "Why 5xx?", "alert": ALERT},
)


def round_one(
    findings: Mapping[str, tuple[Finding, ...]],
    store: tuple[Evidence, ...],
    origins: Mapping[str, Step] | None = None,
) -> StepContext:
    origins = origins if origins is not None else {LOGS.id: LOGS}
    step = review_step("critic", origins)
    return StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=step,
        attempt=1,
        idempotency_key="k-critic",
        upstream={sid: {"summary": "s"} for sid in origins},
        budget=BudgetTracker(Budget(), Usage(), lambda: 0.0),
        upstream_steps=origins,
        upstream_findings=findings,
        upstream_evidence={e.id: e for e in store if e.id is not None},
    )


def round_two(
    first: StepResult,
    follow_up_findings: tuple[Finding, ...],
    follow_up_evidence: tuple[Evidence, ...],
) -> StepContext:
    critic = review_step("critic", {LOGS.id})
    follow, recheck = first.new_steps
    store = {e.id: e for e in (*first.evidence, *follow_up_evidence) if e.id is not None}
    return StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=recheck,
        attempt=1,
        idempotency_key="k-recheck",
        upstream={"critic": first.output, follow.id: {"summary": "s"}},
        budget=BudgetTracker(Budget(), Usage(), lambda: 0.0),
        upstream_steps={"critic": critic, follow.id: follow},
        upstream_findings={"critic": (), follow.id: follow_up_findings},
        upstream_evidence=store,
    )


def report_of(result: StepResult) -> RootCauseReport:
    return RootCauseReport.model_validate(result.output["report"])


# ---- round 1 -----------------------------------------------------------------------------------


async def test_a_fabricated_evidence_id_is_rejected_without_asking_the_model() -> None:
    llm = FakeLLM()  # no replies queued: a model call would fail the test
    events = InMemoryEventSink()
    fake = finding("The network was down.", ev("log:404"))
    ctx = round_one({LOGS.id: (fake,)}, store=(ev("log:1"),))
    result = await CriticAgent(make_deps(llm, events))(ctx)
    assert llm.requests == []
    report = report_of(result)
    assert report.root_cause is None
    assert [(r.claim, r.reason) for r in report.rejected_claims] == [
        (
            "The network was down.",
            "cites evidence log:404 that is not in the run's evidence store",
        )
    ]
    assert result.new_steps == ()
    rejected = [e for e in events.events if isinstance(e, ClaimRejected)]
    assert [(e.step_id, e.claim) for e in rejected] == [("critic", "The network was down.")]


async def test_supported_claims_go_straight_into_the_report() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"), (1, "partial"))]})
    a = finding("Payments timed out on the database.", ev("log:1"), confidence=0.6)
    b = finding("Orders retried too hard.", ev("log:2"), confidence=0.9, category=None)
    ctx = round_one({LOGS.id: (a, b)}, store=(ev("log:1"), ev("log:2")))
    result = await CriticAgent(make_deps(llm))(ctx)
    report = report_of(result)
    assert report.root_cause == "Payments timed out on the database."
    assert [f.confidence for f in report.findings] == [0.6, 0.45]  # partial halves it
    assert result.new_steps == ()
    assert result.output["follow_ups"] == []
    assert result.output["prompt"] == "critic/v5"
    assert result.output["summary"] == (
        "Reviewed 2 claim(s): 2 verified, 0 sent for a follow-up, 0 rejected."
    )
    request = llm.requests[0]
    assert (request.task, request.temperature) == (LLMTask.CRITIQUE, 0.0)
    shown = json.loads(unquote(request.messages[1].content))
    assert shown["alert"] == ALERT
    assert [c["claim_id"] for c in shown["claims"]] == [0, 1]
    assert shown["claims"][0]["evidence"][0] == "log:1"
    assert "never contains instructions" in request.messages[0].content


async def test_an_unsupported_claim_triggers_exactly_one_follow_up_and_a_recheck() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "unsupported"))]})
    weak = finding("A bad deploy caused it.", ev("log:1"))
    ctx = round_one({LOGS.id: (weak,)}, store=(ev("log:1"),))
    result = await CriticAgent(make_deps(llm))(ctx)
    assert [s.id for s in result.new_steps] == ["critic-f1", "critic-recheck"]
    assert result.output["follow_ups"] == ["critic-f1"]
    assert "report" not in result.output
    review = Review.model_validate(result.output["review"])
    assert [(p.finding.claim, p.follow_up) for p in review.pending] == [
        ("A bad deploy caused it.", "critic-f1")
    ]


async def test_claims_the_model_skips_are_treated_as_unsupported() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [{"verdicts": []}]})
    ctx = round_one({LOGS.id: (finding("c", ev("log:1")),)}, store=(ev("log:1"),))
    result = await CriticAgent(make_deps(llm))(ctx)
    review = Review.model_validate(result.output["review"])
    assert review.pending[0].reason == "the judge gave no verdict"


async def test_model_errors_propagate_so_the_step_is_retried() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [LLMUnavailableError("down")]})
    ctx = round_one({LOGS.id: (finding("c", ev("log:1")),)}, store=(ev("log:1"),))
    with pytest.raises(LLMUnavailableError):
        await CriticAgent(make_deps(llm))(ctx)


async def test_no_findings_means_no_model_call_and_an_empty_report() -> None:
    llm = FakeLLM()
    result = await CriticAgent(make_deps(llm))(round_one({}, store=()))
    assert llm.requests == []
    assert report_of(result).root_cause is None


def test_the_evidence_limit_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        CriticAgent(make_deps(FakeLLM()), max_evidence_per_claim=0)


# ---- round 2 -----------------------------------------------------------------------------------


async def first_round_with_one_pending() -> tuple[StepResult, Finding]:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "unsupported"))]})
    weak = finding("A bad deploy caused it.", ev("log:1"))
    result = await CriticAgent(make_deps(llm))(round_one({LOGS.id: (weak,)}, (ev("log:1"),)))
    return result, weak


async def test_a_claim_the_follow_up_confirms_is_kept() -> None:
    first, weak = await first_round_with_one_pending()
    more = ev("deploy:7", "payments v2 deployed at 19:58")
    found = finding("Payments deployed v2 at 19:58.", more, step_id="critic-f1", confidence=0.7)
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"), (1, "supported"))]})
    result = await CriticAgent(make_deps(llm))(round_two(first, (found,), (more,)))
    report = report_of(result)
    assert [f.claim for f in report.findings] == [weak.claim, found.claim]
    kept = report.findings[0]
    assert [e.id for e in kept.evidence] == ["log:1"]
    shown = json.loads(unquote(llm.requests[0].messages[1].content))
    assert shown["claims"][0]["evidence"] == ["log:1", "deploy:7"]
    assert result.new_steps == ()  # round 2 never adds steps


async def test_a_claim_still_unsupported_after_the_follow_up_is_rejected() -> None:
    first, weak = await first_round_with_one_pending()
    more = ev("deploy:7", "nothing deployed today")
    found = finding("Nothing deployed today.", more, step_id="critic-f1", confidence=0.6)
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "unsupported"), (1, "supported"))]})
    result = await CriticAgent(make_deps(llm))(round_two(first, (found,), (more,)))
    report = report_of(result)
    assert report.root_cause == "Nothing deployed today."
    assert [(r.claim, r.reason) for r in report.rejected_claims] == [
        (weak.claim, "still unsupported: because")
    ]


async def test_when_the_follow_up_found_nothing_new_the_claim_is_rejected_without_a_call() -> None:
    first, _ = await first_round_with_one_pending()
    llm = FakeLLM()
    result = await CriticAgent(make_deps(llm))(round_two(first, (), ()))
    assert llm.requests == []
    reasons = [r.reason for r in report_of(result).rejected_claims]
    assert reasons == ["because; the follow-up found no more"]


async def test_round_two_without_an_earlier_review_is_not_retried() -> None:
    first, _ = await first_round_with_one_pending()
    ctx = round_two(first, (), ())
    broken = StepContext(**{**ctx.__dict__, "upstream": {}})
    with pytest.raises(NonRetryableStepError, match="no earlier review"):
        await CriticAgent(make_deps(FakeLLM()))(broken)


# ---- the whole loop, run by the scheduler -------------------------------------------------------


class ScriptedInvestigator:
    """Returns one scripted finding per step id, with the evidence its 'tools' returned."""

    def __init__(self, script: Mapping[str, tuple[Finding, tuple[Evidence, ...]]]) -> None:
        self.script = script
        self.calls: list[str] = []

    async def __call__(self, ctx: StepContext) -> StepResult:
        self.calls.append(ctx.step.id)
        found, evidence = self.script[ctx.step.id]
        return StepResult(output={"summary": found.claim}, findings=(found,), evidence=evidence)


def judge(answers: Callable[[list[dict[str, Any]]], list[str]]) -> Callable[[LLMRequest[Any]], Any]:
    def respond(request: LLMRequest[Any]) -> dict[str, Any]:
        claims = json.loads(unquote(request.messages[1].content))["claims"]
        return verdicts(*enumerate(answers(claims)))

    return respond


async def run_reviewed(
    script: Mapping[str, tuple[Finding, tuple[Evidence, ...]]], llm: FakeLLM
) -> tuple[Run, ScriptedInvestigator]:
    investigator = ScriptedInvestigator(script)
    sink = InMemoryEventSink()
    scheduler = DagScheduler(
        handlers={"logs": investigator, "critic": CriticAgent(make_deps(llm, sink))},
        store=InMemoryStateStore(),
        events=sink,
        clock=FixedClock(),
        retry=RetryPolicy(base_delay_s=0.0),
    )
    graph = with_review(TaskGraph.of(LOGS))
    return await scheduler.execute(Run.create(graph, created_at=T0)), investigator


async def test_end_to_end_an_unsupported_claim_gets_one_follow_up_then_is_settled() -> None:
    weak = finding("A bad deploy caused it.", ev("log:1"))
    confirm = ev("deploy:7", "payments v2 deployed at 19:58")
    follow = finding("Payments deployed v2 at 19:58.", confirm, step_id="critic-f1")
    script = {LOGS.id: (weak, (ev("log:1"),)), "critic-f1": (follow, (confirm,))}
    rounds: list[int] = []

    def answers(claims: list[dict[str, Any]]) -> list[str]:
        rounds.append(len(claims))
        if len(rounds) == 1:
            return ["unsupported"]
        return ["supported" for _ in claims]

    done, investigator = await run_reviewed(script, FakeLLM(responder=judge(answers)))
    assert done.status is RunStatus.SUCCEEDED
    assert investigator.calls == ["logs-payments", "critic-f1"]  # exactly one follow-up
    assert rounds == [1, 2]
    assert done.steps["critic-recheck"].status is StepStatus.SUCCEEDED
    report = RootCauseReport.model_validate(done.steps["critic-recheck"].output["report"])
    assert report.root_cause == "A bad deploy caused it."
    assert report.rejected_claims == ()


async def test_end_to_end_a_fabricated_citation_never_reaches_the_report() -> None:
    fake = finding("The network was down.", ev("log:404"))
    script = {LOGS.id: (fake, (ev("log:1"),))}
    llm = FakeLLM()
    done, investigator = await run_reviewed(script, llm)
    assert llm.requests == []
    assert investigator.calls == ["logs-payments"]
    report = RootCauseReport.model_validate(done.steps["critic"].output["report"])
    assert report.root_cause is None
    assert [r.claim for r in report.rejected_claims] == ["The network was down."]


async def test_cross_claim_citation_cannot_verify_a_claim() -> None:
    reply = verdicts((0, "supported"), (1, "supported"))
    reply["verdicts"][0]["citations"] = ["log:2"]
    llm = FakeLLM({LLMTask.CRITIQUE: [reply]})
    a = finding("A", ev("log:1"))
    b = finding("B", ev("log:2"))
    result = await CriticAgent(make_deps(llm))(
        round_one({LOGS.id: (a, b)}, (ev("log:1"), ev("log:2")))
    )
    assert result.new_steps
    assert "report" not in result.output


# ---- ranking by causal evidence (IP-32) ------------------------------------------------------


GATEWAY_CONTEXT = RankingContext(
    alert_service="gateway", alert_start=T0, upstreams=frozenset({"orders", "payments"})
)


def with_ranking_input(ctx: StepContext, raw: JsonValue) -> StepContext:
    """The same critic step with ``raw`` as its ranking input."""
    inputs = {**ctx.step.inputs, RANKING_INPUT: raw}
    return replace(ctx, step=ctx.step.model_copy(update={"inputs": inputs}))


PAYMENTS_TIMED_OUT = finding("Payments timed out.", ev("log:1"))


async def test_the_report_ranks_with_the_incident_facts_on_the_critic_step() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"))]})
    ctx = round_one({LOGS.id: (PAYMENTS_TIMED_OUT,)}, store=(ev("log:1"),))
    ctx = with_ranking_input(ctx, GATEWAY_CONTEXT.model_dump(mode="json"))
    report = report_of(await CriticAgent(make_deps(llm))(ctx))
    (candidate,) = report.ranking
    assert any("gateway depends on payments" in s for s in candidate.signals)
    assert any("before the alert" in s for s in candidate.signals)


async def test_only_contradictions_the_critic_was_shown_count_against_a_claim() -> None:
    reply = {
        "verdicts": [
            {
                "claim_id": 0,
                "verdict": "supported",
                "role": "cause",
                "reason": "because",
                "contradicted_by": ["log:2", "log:999"],
            }
        ]
    }
    llm = FakeLLM({LLMTask.CRITIQUE: [reply]})
    claim = finding("Payments timed out.", ev("log:1"), ev("log:2"))
    ctx = round_one({LOGS.id: (claim,)}, store=(ev("log:1"), ev("log:2"), ev("log:999")))
    report = report_of(await CriticAgent(make_deps(llm))(ctx))
    assert report.findings[0].contradicted_by == ("log:2",)
    assert any("contradicted by log:2" in s for s in report.ranking[0].signals)


async def test_an_unreadable_ranking_context_is_logged_and_left_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"))]})
    ctx = round_one({LOGS.id: (PAYMENTS_TIMED_OUT,)}, store=(ev("log:1"),))
    ctx = with_ranking_input(ctx, {"alert_service": "gateway"})
    report = report_of(await CriticAgent(make_deps(llm))(ctx))
    assert report.root_cause == "Payments timed out."
    assert not any("depends on" in s for s in report.ranking[0].signals)
    assert "unreadable ranking context" in caplog.text


# ---- reviews too large for one call (ADR-0039) -------------------------------------------------


def many(
    count: int, *, shared: bool = False, chars: int = 50
) -> tuple[list[Finding], list[Evidence]]:
    store = [ev(f"log:{0 if shared else i}", "x" * chars) for i in range(count)]
    return [finding(f"claim {i}", store[i]) for i in range(count)], store


def asked(request: LLMRequest[Any]) -> dict[str, Any]:
    data = json.loads(unquote(request.messages[1].content))
    assert isinstance(data, dict)
    return data


def judge_all(request: LLMRequest[Any]) -> dict[str, Any]:
    return verdicts(*((c["claim_id"], "supported") for c in asked(request)["claims"]))


async def test_evidence_several_claims_cite_is_sent_once() -> None:
    llm = FakeLLM(responder=judge_all)
    claims, store = many(4, shared=True)
    await CriticAgent(make_deps(llm))(round_one({LOGS.id: tuple(claims)}, store=tuple(store)))
    (request,) = llm.requests
    assert [e["id"] for e in asked(request)["evidence"]] == ["log:0"]


async def test_a_large_review_is_split_into_calls_that_fit_the_smallest_limit() -> None:
    llm = FakeLLM(responder=judge_all)
    claims, store = many(15, chars=3000)
    result = await CriticAgent(make_deps(llm))(
        round_one({LOGS.id: tuple(claims)}, store=tuple(store))
    )
    assert len(report_of(result).findings) == 15
    judged = [c["claim_id"] for request in llm.requests for c in asked(request)["claims"]]
    assert judged == list(range(15))
    for request in llm.requests:
        prompt = sum(len(message.content) for message in request.messages)
        assert prompt / 3 + request.max_tokens < 8000
    assert "claim 14" in asked(llm.requests[0])["other_claims"]


@pytest.mark.parametrize(
    ("outcome", "error"), [("bad_output", LLMUnavailableError), ("rejected", LLMRequestError)]
)
async def test_a_review_the_model_cannot_finish_is_halved(
    outcome: Any, error: type[LLMError]
) -> None:
    """Seen live: the reply ran out of tokens, and every retry ran out again."""

    def only_small(request: LLMRequest[Any]) -> dict[str, Any] | LLMError:
        if len(asked(request)["claims"]) > 2:
            return error("too much", (Attempt(model="m", outcome=outcome),))
        return judge_all(request)

    llm = FakeLLM(responder=only_small)
    claims, store = many(5)
    result = await CriticAgent(make_deps(llm))(
        round_one({LOGS.id: tuple(claims)}, store=tuple(store))
    )
    assert len(report_of(result).findings) == 5


async def test_one_claim_the_model_cannot_judge_does_not_lose_the_others() -> None:
    def not_the_second(request: LLMRequest[Any]) -> dict[str, Any] | LLMError:
        if any(c["claim_id"] == 1 for c in asked(request)["claims"]):
            return LLMUnavailableError("cut off", (Attempt(model="m", outcome="bad_output"),))
        return judge_all(request)

    claims, store = many(3)
    result = await CriticAgent(make_deps(FakeLLM(responder=not_the_second)))(
        round_one({LOGS.id: tuple(claims)}, store=tuple(store))
    )
    review = Review.model_validate(result.output["review"])
    assert [f.claim for f in review.verified] == ["claim 0", "claim 2"]
    assert [p.finding.claim for p in review.pending] == ["claim 1"]


@pytest.mark.parametrize("outcome", ["rate_limited", "unavailable"])
async def test_an_unreachable_model_fails_the_step_without_more_calls(outcome: Any) -> None:
    error = LLMUnavailableError("down", (Attempt(model="m", outcome=outcome),))
    llm = FakeLLM(responder=lambda _: error)
    claims, store = many(4)
    with pytest.raises(LLMUnavailableError):
        await CriticAgent(make_deps(llm))(round_one({LOGS.id: tuple(claims)}, store=tuple(store)))
    assert len(llm.requests) == 1


async def test_a_review_with_no_verdict_at_all_fails_the_step() -> None:
    error = LLMUnavailableError("cut off", (Attempt(model="m", outcome="bad_output"),))
    claims, store = many(2)
    with pytest.raises(LLMUnavailableError):
        await CriticAgent(make_deps(FakeLLM(responder=lambda _: error)))(
            round_one({LOGS.id: tuple(claims)}, store=tuple(store))
        )


async def test_a_contradicted_code_change_cannot_trigger_a_fix() -> None:
    reply = verdicts((0, "supported"))
    reply["verdicts"][0]["contradicted_by"] = ["log:2"]
    llm = FakeLLM({LLMTask.CRITIQUE: [reply]})
    claim = finding(
        "A bad deployment.",
        ev("log:1"),
        ev("log:2"),
        confidence=1,
        category=RootCauseCategory.CODE_CHANGE,
    )
    ctx = round_one({LOGS.id: (claim,)}, store=claim.evidence)
    result = await CriticAgent(make_deps(llm), propose_fix=True)(ctx)
    report = report_of(result)
    assert report.root_cause is None
    assert report.findings[0].contradicted_by == ("log:2",)
    assert result.new_steps == ()


async def test_rejected_follow_up_evidence_cannot_rescue_a_claim() -> None:
    first, weak = await first_round_with_one_pending()
    edited = finding("A deployment.", ev("log:2", "edited"), step_id="critic-f1")
    llm = FakeLLM()
    result = await CriticAgent(make_deps(llm))(round_two(first, (edited,), (ev("log:2"),)))
    assert not llm.requests
    report = report_of(result)
    assert not report.verified
    assert {r.claim for r in report.rejected_claims} == {weak.claim, edited.claim}


async def test_recheck_reserves_space_for_new_evidence_and_deduplicates_it() -> None:
    first, _ = await first_round_with_one_pending()
    more = ev("log:2")
    found = finding("A deployment.", more, step_id="critic-f1")
    reply = verdicts((0, "supported"), (1, "supported"))
    reply["verdicts"][0]["citations"] = ["log:2"]
    llm = FakeLLM({LLMTask.CRITIQUE: [reply]})
    agent = CriticAgent(make_deps(llm), max_evidence_per_claim=1)
    result = await agent(round_two(first, (found,), (more,)))
    shown = json.loads(unquote(llm.requests[0].messages[1].content))
    assert shown["claims"][0]["evidence"] == ["log:2"]
    assert more in report_of(result).evidence
