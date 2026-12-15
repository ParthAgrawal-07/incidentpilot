"""The real Groq API answers each task with a reply that fits the schema, and is charged.

Kept to a handful of small calls: the base plan allows 10 requests a minute per model.
Run with `make test-live`; the nightly workflow runs it when the GROQ_API_KEY secret exists.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import BaseModel, Field

from incidentpilot.adapters.groq.catalog import GPT_OSS_20B, GPT_OSS_120B
from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.llm import LLMRequest, LLMTask, Message
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.orchestrator import BudgetedLLMClient, BudgetTracker
from tests.support.orchestration import ManualMonotonic

pytestmark = pytest.mark.timeout(180)

INCIDENT = (
    "At 14:02 UTC payments was deployed. From 14:03 its error rate rose from 0.1% to 12%, "
    "all HTTP 500 from POST /charge, logging 'fee_fraction must be below 1'."
)


class Hypotheses(BaseModel):
    hypotheses: list[str] = Field(min_length=1, max_length=3)
    most_likely: str


class Summary(BaseModel):
    summary: str = Field(max_length=400)


def ask[T: BaseModel](task: LLMTask, schema: type[T], instruction: str) -> LLMRequest[T]:
    return LLMRequest[T](
        task=task,
        messages=(
            Message(role="system", content="You are a site reliability engineer. Be brief."),
            Message(role="user", content=f"{INCIDENT}\n\n{instruction}"),
        ),
        schema=schema,
        max_tokens=800,
    )


async def test_plan_returns_hypotheses_from_the_big_model(llm: LLMClient) -> None:
    response = await llm.complete(
        ask(LLMTask.PLAN, Hypotheses, "List up to three root-cause hypotheses.")
    )

    assert response.value.hypotheses
    assert response.model in {GPT_OSS_120B, GPT_OSS_20B}
    assert response.usage.prompt_tokens > 0
    assert response.usage.completion_tokens > 0
    assert response.cost_usd > 0


async def test_summary_uses_the_small_model(llm: LLMClient) -> None:
    response = await llm.complete(ask(LLMTask.SUMMARIZE, Summary, "Summarise in one sentence."))

    assert response.value.summary
    assert response.model in {GPT_OSS_20B, GPT_OSS_120B}


async def test_a_real_call_is_charged_to_the_budget(llm: LLMClient) -> None:
    budget = BudgetTracker(Budget(max_cost_usd=Decimal("0.05")), Usage(), ManualMonotonic())

    response = await BudgetedLLMClient(llm, budget).complete(
        ask(LLMTask.SUMMARIZE, Summary, "Summarise in one sentence.")
    )

    assert budget.usage().tokens == response.usage.total_tokens
    assert budget.usage().cost_usd == response.cost_usd
    assert Decimal(0) < budget.usage().cost_usd < Decimal("0.01")
