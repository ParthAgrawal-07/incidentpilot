"""A real model reads scripted log lines and reports grounded findings through the logs agent.

One small call. The tools are scripted, so only the model is live; every finding it keeps must
cite evidence the tools returned (FR-5), whatever the model wrote.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import JsonValue

from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.logs import LogsAgent
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.graph import Step
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.tools import ToolItem, ToolResult, ToolSpec
from incidentpilot.orchestrator import BudgetTracker
from incidentpilot.orchestrator.context import StepContext
from tests.support.orchestration import ManualMonotonic

pytestmark = pytest.mark.timeout(180)

STARTS = datetime(2026, 12, 15, 14, 3, tzinfo=UTC)
LINES = (
    "ERROR POST /charge failed: fee_fraction must be below 1 (got 1.5)",
    "ERROR POST /charge failed: fee_fraction must be below 1 (got 1.5)",
    "INFO GET /health ok",
)


class ScriptedLogs:
    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return (ToolSpec(name="search_logs"),)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        return ToolResult(
            tool=tool,
            source="loki",
            query=str(arguments["logql"]),
            items=tuple(
                ToolItem(
                    citation_id=f"log:{tool}-{i}",
                    observed_at=STARTS + timedelta(seconds=i),
                    summary=line,
                )
                for i, line in enumerate(LINES)
            ),
        )


class Clock:
    def now(self) -> datetime:
        return STARTS + timedelta(minutes=20)


async def test_logs_agent_finds_the_error_and_cites_it(llm: LLMClient) -> None:
    alert = Alert(
        name="HighErrorRate", service="payments", severity=Severity.CRITICAL, starts_at=STARTS
    )
    agent = LogsAgent(
        AgentDeps(ScriptedLogs(), llm, PromptRegistry(), InMemoryEventSink(), Clock())
    )
    budget = BudgetTracker(Budget(max_tokens=20_000), Usage(), ManualMonotonic())
    ctx = StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=Step(
            id="logs-payments",
            action="logs_agent",
            inputs={
                "service": "payments",
                "question": "Why is payments returning 500?",
                "alert": alert.model_dump(mode="json"),
            },
        ),
        attempt=1,
        idempotency_key="live-logs",
        upstream={},
        budget=budget,
    )

    out = await agent(ctx)

    assert out.findings, out.output
    known = {f"log:search_logs-{i}" for i in range(len(LINES))}
    for finding in out.findings:
        assert {e.id for e in finding.evidence} <= known
    assert "fee_fraction" in " ".join(f.claim for f in out.findings) + str(out.output["summary"])
    assert budget.usage().tokens > 0
