"""The LangGraph rebuild of the investigation (IP-23) gives the same run as the DAG scheduler."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from comparisons.langgraph_flow import LangGraphFlow
from incidentpilot.adapters.events import LoggingEventSink
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import InMemoryStateStore
from incidentpilot.agents.planner import Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.api.report import build_report
from incidentpilot.bootstrap import investigator_handlers
from incidentpilot.domain.budget import Budget
from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.llm import LLMRequest, LLMTask
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.run import Run, RunStatus, StepStatus
from incidentpilot.domain.tools import ToolItem, ToolResult
from incidentpilot.orchestrator.scheduler import DagScheduler
from tests.support.tools import FakeTools

STARTS = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
ALERT = Alert(
    name="HighErrorRate",
    service="payments",
    severity=Severity.CRITICAL,
    summary="5xx above 5%",
    starts_at=STARTS,
)
CATALOG = ServiceCatalog.of(ServiceInfo(name="payments"), ServiceInfo(name="orders"))
LOGS = ToolResult(
    tool="search_logs",
    source="loki",
    query='{service="payments"}',
    items=(
        ToolItem(
            citation_id="log:1", observed_at=STARTS, summary="ERROR fee_fraction must be below 1"
        ),
    ),
)
Responder = Callable[[LLMRequest[Any]], dict[str, Any]]


def answers(verdict: str = "supported", steps: int = 1) -> Responder:
    def answer(request: LLMRequest[Any]) -> dict[str, Any]:
        if request.task is LLMTask.PLAN:
            plan = [{"id": "logs-payments", "kind": "logs", "service": "payments"}]
            if steps > 1:
                plan.append({"id": "logs-orders", "kind": "logs", "service": "orders"})
            return {"rationale": "Check the logs.", "steps": plan}
        if request.task is LLMTask.CRITIQUE:
            return {
                "verdicts": [
                    {
                        "claim_id": 0,
                        "role": "cause",
                        "verdict": verdict,
                        "reason": "The log line shows the validation error.",
                        "citations": ["log:1"] if verdict == "supported" else [],
                    }
                ]
            }
        return {
            "summary": "Payments rejects charges: fee_fraction must be below 1.",
            "claims": [
                {
                    "claim": "Charges fail validation of fee_fraction.",
                    "citations": ["log:1"],
                    "confidence": 0.9,
                    "category": "code_change",
                }
            ],
        }

    return answer


class Broken(FakeTools):
    """Tools that always fail, so every investigator attempt fails."""

    async def call(self, tool: str, arguments: Any) -> ToolResult:
        raise ConnectionError("loki is down")


def flow(
    responder: Responder,
    tools: FakeTools | None = None,
    budget: Budget | None = None,
    checkpointer: InMemorySaver | None = None,
) -> LangGraphFlow:
    llm = FakeLLM(responder=responder)
    port = tools or FakeTools({"search_logs": LOGS})
    return LangGraphFlow(
        planner=Planner(llm, PromptRegistry()),
        catalog=CATALOG,
        handlers=investigator_handlers(port, llm, LoggingEventSink(), _Clock()),
        budget=budget or Budget(),
        checkpointer=checkpointer,
        retry_delay_s=0.0,
    )


class _Clock:
    def now(self) -> datetime:
        return STARTS


async def scheduled(
    responder: Responder, tools: FakeTools | None = None, budget: Budget | None = None
) -> Run:
    """The same investigation on the product's own DagScheduler."""
    llm = FakeLLM(responder=responder)
    port = tools or FakeTools({"search_logs": LOGS})
    plan = await Planner(llm, PromptRegistry()).plan(ALERT, CATALOG, budget)
    scheduler = DagScheduler(
        investigator_handlers(port, llm, LoggingEventSink(), _Clock()),
        InMemoryStateStore(),
        LoggingEventSink(),
        _Clock(),
        sleep=_no_sleep,
    )
    return await scheduler.execute(plan.start_run(STARTS, budget or Budget()))


async def _no_sleep(_s: float) -> None:
    return None


def shape(run: Run) -> dict[str, Any]:
    """What the comparison cares about: statuses, steps, findings and tokens."""
    report = build_report(run)
    return {
        "status": run.status,
        "steps": {s: (run.steps[s].status, run.steps[s].attempts) for s in run.graph.ids},
        "findings": [(f.claim, f.service, f.confidence) for f in report.findings],
        "tokens": run.usage.tokens,
        "steps_used": run.usage.steps,
    }


@pytest.mark.parametrize(
    ("verdict", "steps"),
    [("supported", 1), ("supported", 2), ("unsupported", 1), ("partial", 2)],
    ids=["one-step", "two-in-parallel", "rejected-after-follow-up", "follow-ups-for-two"],
)
async def test_the_langgraph_run_matches_the_scheduler(verdict: str, steps: int) -> None:
    responder = answers(verdict, steps)
    expected = await scheduled(responder)
    actual = await flow(responder).investigate(ALERT)
    assert shape(actual) == shape(expected)
    assert actual.status in {RunStatus.SUCCEEDED, RunStatus.PARTIAL}


async def test_the_critic_follow_ups_join_the_graph() -> None:
    run = await flow(answers("unsupported")).investigate(ALERT)
    assert "critic-recheck" in run.graph.ids
    assert len(run.graph.ids) > 2
    assert all(state.status is not StepStatus.PENDING for state in run.steps.values())


async def test_a_failing_agent_is_retried_then_degrades_the_run() -> None:
    tools = Broken({"search_logs": LOGS})
    expected = await scheduled(answers(), tools)
    actual = await flow(answers(), tools).investigate(ALERT)
    assert shape(actual) == shape(expected)
    step = actual.steps["logs-payments"]
    assert step.status is StepStatus.FAILED


async def test_no_step_starts_once_the_budget_is_spent() -> None:
    budget = Budget(max_tokens=1)
    run = await flow(answers(), budget=budget).investigate(ALERT)
    assert shape(run) == shape(await scheduled(answers(), budget=budget))
    assert run.status is RunStatus.FAILED
    assert run.reason is not None
    assert "budget exhausted" in run.reason
    assert {s.status for s in run.steps.values()} == {StepStatus.SKIPPED}


async def test_the_state_is_checkpointed_under_the_run_id() -> None:
    saver = InMemorySaver()
    run_id = uuid4()
    run = await flow(answers(), checkpointer=saver).investigate(ALERT, run_id)

    graph = flow(answers(), checkpointer=saver).build()
    saved = await graph.aget_state({"configurable": {"thread_id": str(run_id)}})
    assert saved.values["run"] == run
    history = [
        s async for s in graph.aget_state_history({"configurable": {"thread_id": str(run_id)}})
    ]
    assert len(history) >= 4  # plan, the step wave, collect, finish


async def test_usage_adds_up_the_plan_and_every_step() -> None:
    run = await flow(answers(steps=2)).investigate(ALERT)
    assert run.usage.steps == len(run.graph.ids)
    assert run.usage.tokens > 0
    assert run.usage.cost_usd >= Decimal(0)
    assert run.usage.wall_s >= 0


def test_the_product_never_imports_langgraph() -> None:
    """The Docker image leaves the comparison group out, so src/ must not need it (ADR-0025)."""
    src = Path(__file__).resolve().parents[2] / "src"
    offenders = [
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if re.search(
            r"^\s*(from|import)\s+(langgraph|langchain|comparisons)\b", path.read_text(), re.M
        )
    ]
    assert offenders == []
