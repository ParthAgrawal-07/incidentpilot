"""Shared pieces of the nightly LLM evals (IP-20): the scripted logs run and the judge settings.

DeepEval and RAGAS are not project dependencies: the nightly workflow adds them with
``uv run --with``. Tests import them with ``pytest.importorskip`` so a plain ``make test-live``
skips the eval tests instead of failing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import JsonValue

from incidentpilot.adapters.groq.catalog import GPT_OSS_120B
from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.agents.base import AgentDeps
from incidentpilot.agents.guard import ToolResultGuard
from incidentpilot.agents.logs import LogsAgent
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.config import Settings
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.graph import Step
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.run import StepResult
from incidentpilot.domain.tools import ToolItem, ToolResult, ToolSpec
from incidentpilot.orchestrator import BudgetTracker
from incidentpilot.orchestrator.context import StepContext
from tests.support.orchestration import ManualMonotonic

JUDGE_MODEL = GPT_OSS_120B
STARTS = datetime(2026, 12, 17, 2, 0, tzinfo=UTC)
QUESTION = "Why is payments returning 500?"


class ScriptedLogs:
    """A logs tool that always returns the same lines, so only the model is live."""

    def __init__(self, lines: tuple[str, ...]) -> None:
        self.lines = lines

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return (ToolSpec(name="search_logs"),)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        return ToolResult(
            tool=tool,
            source="loki",
            query=str(arguments.get("logql", "")),
            items=tuple(
                ToolItem(
                    citation_id=f"log:{i}",
                    observed_at=STARTS + timedelta(seconds=i),
                    summary=line,
                )
                for i, line in enumerate(self.lines)
            ),
        )


class Clock:
    def now(self) -> datetime:
        return STARTS + timedelta(minutes=20)


async def run_logs_agent(
    llm: LLMClient, lines: tuple[str, ...], guard: ToolResultGuard | None = None
) -> StepResult:
    """The logs agent on one payments alert, reading ``lines`` as its only evidence.

    ``guard`` replaces the default guardrails (pattern checks only), e.g. to add Prompt Guard.
    """
    alert = Alert(
        name="HighErrorRate", service="payments", severity=Severity.CRITICAL, starts_at=STARTS
    )
    deps = AgentDeps(ScriptedLogs(lines), llm, PromptRegistry(), InMemoryEventSink(), Clock())
    if guard is not None:
        deps = replace(deps, guard=guard)
    agent = LogsAgent(deps)
    ctx = StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=Step(
            id="logs-payments",
            action="logs_agent",
            inputs={
                "service": "payments",
                "question": QUESTION,
                "alert": alert.model_dump(mode="json"),
            },
        ),
        attempt=1,
        idempotency_key=f"eval-{uuid4().hex[:8]}",
        upstream={},
        budget=BudgetTracker(Budget(max_tokens=20_000), Usage(), ManualMonotonic()),
    )
    return await agent(ctx)


def judge_connection(settings: Settings) -> tuple[str, str]:
    """(api key, OpenAI-compatible base URL) for the judge model on Groq."""
    assert settings.groq_api_key is not None
    return settings.groq_api_key.get_secret_value(), str(settings.groq_base_url)
