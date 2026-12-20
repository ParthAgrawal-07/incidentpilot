"""Early exit (IP-25, ADR-0032): the graph split, the early critic and the cancellations."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.agents.critic import CriticAgent
from incidentpilot.agents.planner import Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.config import Optimization, Settings
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.early_exit import (
    EARLY_CRITIC_ID,
    EARLY_EXIT_INPUT,
    EarlyExit,
    confirms,
    early_exit_of,
    with_early_review,
)
from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.llm import LLMTask
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import CRITIC_ACTION, RANKING_INPUT, review_step, with_review
from incidentpilot.domain.run import RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import StepContext
from tests.support.orchestration import NOW, Recorder, harness, new_run, step
from tests.unit.test_critic import LOGS, ev, finding, make_deps, report_of, verdicts


def investigator(step_id: str, service: str, *deps: str) -> Step:
    return step(step_id, *deps, action="work", inputs={"service": service})


def planned() -> TaskGraph:
    return with_review(
        TaskGraph.of(
            investigator("logs-payments", "payments"),
            investigator("metrics-payments", "payments"),
            investigator("code-payments", "payments", "logs-payments"),
            investigator("logs-orders", "orders"),
            investigator("metrics-orders", "orders", "logs-orders"),
        )
    )


# ---------- the graph ----------


def test_the_early_critic_reviews_the_alerting_service_and_gates_the_rest() -> None:
    graph = with_early_review(planned(), "Payments", 0.85)

    early = graph.step(EARLY_CRITIC_ID)
    assert early.action == CRITIC_ACTION
    assert early.join
    assert early.depends_on == {"logs-payments", "metrics-payments", "code-payments"}
    plan = early_exit_of(early)
    assert plan == EarlyExit(threshold=0.85, cancel=("critic", "logs-orders", "metrics-orders"))
    for gated in ("logs-orders", "metrics-orders", "critic"):
        assert EARLY_CRITIC_ID in graph.step(gated).depends_on
        assert graph.step(gated).join
    assert graph.step("metrics-orders").depends_on == {"logs-orders", EARLY_CRITIC_ID}
    assert not graph.step("logs-payments").join


def test_steps_the_alerting_service_needs_are_reviewed_early_too() -> None:
    graph = with_review(
        TaskGraph.of(
            investigator("logs-orders", "orders"),
            investigator("code-payments", "payments", "logs-orders"),
            investigator("metrics-inventory", "inventory"),
        )
    )
    early = with_early_review(graph, "payments", 0.9).step(EARLY_CRITIC_ID)
    assert early.depends_on == {"code-payments", "logs-orders"}


@pytest.mark.parametrize(
    "graph",
    [
        TaskGraph.of(investigator("logs-payments", "payments")),  # no critic
        with_review(TaskGraph.of(investigator("logs-payments", "payments"))),  # nothing to skip
        with_review(TaskGraph.of(investigator("logs-orders", "orders"))),  # nothing to review
    ],
)
def test_the_graph_is_unchanged_when_an_early_review_could_save_nothing(
    graph: TaskGraph,
) -> None:
    assert with_early_review(graph, "payments", 0.85) is graph


def test_the_ranking_context_and_a_free_id_are_kept() -> None:
    base = planned()
    final = base.step("critic").model_copy(update={"inputs": {"round": 1, RANKING_INPUT: {}}})
    taken = TaskGraph.of(
        *(final if s.id == "critic" else s for s in base.steps),
        investigator(EARLY_CRITIC_ID, "inventory"),
    )
    graph = with_early_review(taken, "payments", 0.85)
    early = graph.step(f"{EARLY_CRITIC_ID}-2")
    assert early.inputs[RANKING_INPUT] == {}


@pytest.mark.parametrize(
    "raw", [None, "yes", {"threshold": 0.0, "cancel": ["a"]}, {"threshold": 0.9, "cancel": []}]
)
def test_an_ordinary_or_unreadable_critic_step_has_no_early_exit(raw: JsonValue) -> None:
    inputs: dict[str, JsonValue] = {"round": 1}
    if raw is not None:
        inputs[EARLY_EXIT_INPUT] = raw
    assert early_exit_of(Step(id="critic", action=CRITIC_ACTION, inputs=inputs)) is None


@pytest.mark.parametrize(
    ("confidence", "verified", "settled"),
    [(0.85, True, True), (0.99, True, True), (0.84, True, False), (0.99, False, False)],
)
def test_only_a_named_cause_at_the_bar_settles_the_review(
    confidence: float, verified: bool, settled: bool
) -> None:
    plan = EarlyExit(threshold=0.85, cancel=("critic",))
    assert confirms(confidence, verified, plan) is settled


# ---------- the run's outcome ----------


def test_a_run_whose_unneeded_steps_were_cancelled_succeeded() -> None:
    run = new_run(step("a"), step("b"))
    run = run.with_step("a", StepState(status=StepStatus.SUCCEEDED, attempts=1))
    run = run.with_step("b", StepState(status=StepStatus.CANCELLED))
    assert run.outcome() is RunStatus.SUCCEEDED


def test_a_run_with_only_cancelled_steps_did_not_succeed() -> None:
    run = new_run(step("a")).with_step("a", StepState(status=StepStatus.CANCELLED))
    assert run.outcome() is RunStatus.FAILED


def test_a_join_step_may_start_after_a_cancelled_dependency() -> None:
    run = new_run(step("a"), step("j", "a", join=True))
    run = run.with_step("a", StepState(status=StepStatus.CANCELLED))
    assert run.ready_steps() == ("j",)


# ---------- the scheduler ----------


class Exiter:
    """A handler that cancels ``targets`` when ``step_id`` succeeds."""

    def __init__(self, recorder: Recorder, step_id: str, targets: frozenset[str]) -> None:
        self.recorder = recorder
        self.step_id = step_id
        self.targets = targets

    async def __call__(self, ctx: StepContext) -> StepResult:
        result = await self.recorder(ctx)
        if ctx.step.id == self.step_id:
            return result.model_copy(update={"cancel": self.targets})
        return result


async def test_cancelling_skips_pending_steps_and_stops_running_ones() -> None:
    recorder = Recorder(script={"slow": [5.0]})
    h = harness(
        handlers={"work": Exiter(recorder, "gate", frozenset({"slow", "later", "unknown"}))}
    )
    run = new_run(step("gate"), step("slow"), step("later", "gate"), step("after", "later"))

    finished = await h.scheduler.execute(run)

    assert finished.status is RunStatus.SUCCEEDED
    statuses = {k: v.status for k, v in finished.steps.items()}
    assert statuses == {
        "gate": StepStatus.SUCCEEDED,
        "slow": StepStatus.CANCELLED,
        "later": StepStatus.CANCELLED,
        "after": StepStatus.CANCELLED,  # its dependency was cancelled, so it is not needed
    }
    assert recorder.attempts_of("later") == 0
    assert recorder.attempts_of("after") == 0
    assert recorder.running == 0  # no orphaned handler is still going
    assert "confirmed the root cause" in (finished.steps["slow"].error or "")


async def test_a_finished_step_keeps_its_result_and_its_cost() -> None:
    recorder = Recorder(charge={"done": Usage(tokens=500)})
    h = harness(handlers={"work": Exiter(recorder, "gate", frozenset({"done"}))})
    run = new_run(step("done"), step("gate", "done"), budget=Budget(max_tokens=10_000))

    finished = await h.scheduler.execute(run)

    assert finished.steps["done"].status is StepStatus.SUCCEEDED
    assert finished.usage.tokens == 500
    assert finished.usage.steps == 2


async def test_a_cancelled_pending_step_is_never_charged() -> None:
    recorder = Recorder()
    h = harness(handlers={"work": Exiter(recorder, "gate", frozenset({"later"}))})
    finished = await h.scheduler.execute(new_run(step("gate"), step("later", "gate")))
    assert finished.usage.steps == 1


async def test_a_reused_result_cancels_again_on_resume() -> None:
    recorder = Recorder()
    h = harness(handlers={"work": Exiter(recorder, "gate", frozenset({"later"}))})
    run = new_run(step("gate"), step("later", "gate"))
    await h.store.put_step_result(
        run.idempotency_key("gate"), StepResult(cancel=frozenset({"later"}))
    )
    finished = await h.scheduler.execute(run)
    assert finished.steps["later"].status is StepStatus.CANCELLED
    assert recorder.calls == []


# ---------- the early critic ----------


DB_P95 = (
    "histogram_quantile(0.95, sum by (le) "
    '(rate(db_query_duration_seconds_bucket{service="payments"}[1m])))'
)


def early_context(plan: EarlyExit, confidence: float, telemetry: bool = True) -> StepContext:
    """An early review of one payments finding. With ``telemetry``, the run also holds a
    metric showing payments' database queries slowed down, which backs the claim (ADR-0043)."""
    store = [ev("log:1")]
    found = finding("Pool exhausted", *store, confidence=confidence)
    inputs: dict[str, JsonValue] = {"round": 1, EARLY_EXIT_INPUT: plan.model_dump(mode="json")}
    if telemetry:
        store.append(
            Evidence(
                id="metric:db",
                source="prometheus",
                query=DB_P95,
                summary="{}: last 1.6, min 0.005, max 1.6, mean 0.8 over 40 points",
                observed_at=NOW,
            )
        )
        inputs[RANKING_INPUT] = RankingContext(
            alert_service="payments", alert_start=NOW, alert_name="HighLatency"
        ).model_dump(mode="json")
    step_ = review_step(EARLY_CRITIC_ID, {LOGS.id}).model_copy(update={"inputs": inputs})
    return StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=step_,
        attempt=1,
        idempotency_key="k-early",
        upstream={LOGS.id: {"summary": "s"}},
        budget=BudgetTracker(Budget(), Usage(), lambda: 0.0),
        upstream_steps={LOGS.id: LOGS},
        upstream_findings={LOGS.id: (found,)},
        upstream_evidence={e.id: e for e in store if e.id},
    )


async def test_a_confident_model_alone_never_exits_early() -> None:
    """The model's own 0.99 is not enough: with no metric to back the claim, the calibrated
    confidence stays under the bar and the rest of the run goes on (ADR-0043)."""
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"))]})
    plan = EarlyExit(threshold=0.85, cancel=("critic", "logs-orders"))

    result = await CriticAgent(make_deps(llm))(early_context(plan, 0.99, telemetry=False))

    assert result.cancel == frozenset()
    assert result.output["early_exit"] is False


async def test_a_confirmed_cause_writes_the_report_and_cancels_the_rest() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"))]})
    plan = EarlyExit(threshold=0.85, cancel=("critic", "logs-orders"))

    result = await CriticAgent(make_deps(llm))(early_context(plan, 0.9))

    assert result.cancel == {"critic", "logs-orders"}
    assert result.output["early_exit"] is True
    assert report_of(result).root_cause == "Pool exhausted"
    assert result.new_steps == ()


async def test_a_cause_below_the_bar_lets_the_run_go_on() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "supported"))]})
    plan = EarlyExit(threshold=0.95, cancel=("critic",))

    result = await CriticAgent(make_deps(llm))(early_context(plan, 0.9, telemetry=False))

    assert result.cancel == frozenset()
    assert result.output["early_exit"] is False
    assert "report" not in result.output
    assert result.new_steps == ()  # no follow-ups: the final critic does those


async def test_an_unsupported_claim_never_exits_and_gets_no_follow_up() -> None:
    llm = FakeLLM({LLMTask.CRITIQUE: [verdicts((0, "unsupported"))]})
    plan = EarlyExit(threshold=0.5, cancel=("critic",))

    result = await CriticAgent(make_deps(llm))(early_context(plan, 0.9))

    assert result.cancel == frozenset()
    assert result.new_steps == ()


# ---------- wiring ----------


def respond(request: Any) -> dict[str, Any]:
    return {
        "rationale": "r",
        "steps": [
            {"id": "logs-payments", "kind": "logs", "service": "payments"},
            {"id": "logs-orders", "kind": "logs", "service": "orders"},
        ],
    }


ALERT = Alert(name="HighErrorRate", service="payments", severity=Severity.CRITICAL, starts_at=NOW)
CATALOG = ServiceCatalog.of(ServiceInfo(name="payments"), ServiceInfo(name="orders"))


@pytest.mark.parametrize(("confidence", "early"), [(None, False), (0.85, True)])
async def test_the_planner_adds_the_early_critic_only_in_v2(
    confidence: float | None, early: bool
) -> None:
    planner = Planner(
        FakeLLM(responder=respond), PromptRegistry(), early_exit_confidence=confidence
    )
    plan = await planner.plan(ALERT, CATALOG)
    assert (EARLY_CRITIC_ID in plan.graph.ids) is early


def test_v1_settings_keep_the_old_fan_out_and_no_early_exit() -> None:
    v1 = Settings(worker_concurrency=3, fanout_concurrency=6)
    v2 = v1.model_copy(update={"optimizations": frozenset({Optimization.PARALLEL_EARLY_EXIT})})
    assert (v1.step_concurrency(), v1.early_exit_threshold()) == (3, None)
    assert (v2.step_concurrency(), v2.early_exit_threshold()) == (6, 0.85)
