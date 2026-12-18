"""LlmOnlyBaseline: one model call that sees only the alert (IP-37)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.agents.llm_only import Answer, LlmOnlyBaseline
from incidentpilot.domain.llm import Attempt, LLMError, LLMTask, TokenUsage
from incidentpilot.domain.models import Alert, Severity

ALERT = Alert(
    name="HighLatency",
    service="gateway",
    severity=Severity.WARNING,
    summary="p95 above 1s",
    starts_at=datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
)


def hyp(service: str, confidence: float, citations: list[str] | None = None) -> dict[str, Any]:
    return {
        "claim": f"{service} is slow",
        "service": service,
        "category": "database",
        "confidence": confidence,
        "citations": citations or [],
    }


async def test_one_call_ranks_hypotheses_by_confidence_and_keeps_three() -> None:
    reply = {
        "answer": [hyp("orders", 0.3), hyp("payments", 0.9), hyp("gateway", 0.6), hyp("db", 0.1)]
    }
    llm = FakeLLM({LLMTask.PLAN: [reply]})

    out = await LlmOnlyBaseline(llm=llm).investigate(ALERT)

    assert len(llm.requests) == 1
    assert [h.service for h in out.hypotheses] == ["payments", "gateway", "orders"]
    assert (out.turns, out.tool_calls, out.evidence, out.error) == (1, 0, {}, None)
    assert out.prompt == "llm_only/v1"


async def test_it_sees_only_the_quoted_alert_at_temperature_zero() -> None:
    llm = FakeLLM({LLMTask.PLAN: [{"answer": []}]})

    await LlmOnlyBaseline(llm=llm).investigate(ALERT)

    request = llm.requests[0]
    assert request.temperature == 0.0
    assert request.schema_ is Answer
    assert "untrusted" in request.messages[1].content.lower()
    assert "gateway" in request.messages[1].content
    assert "Tools you can call" not in request.messages[0].content


async def test_invented_citations_are_dropped_so_nothing_counts_as_cited() -> None:
    llm = FakeLLM({LLMTask.PLAN: [{"answer": [hyp("orders", 0.8, ["log:1"])]}]})

    out = await LlmOnlyBaseline(llm=llm).investigate(ALERT)

    assert out.hypotheses[0].citations == []
    assert out.cited == frozenset()


async def test_an_llm_failure_returns_no_hypotheses_and_keeps_its_cost() -> None:
    attempt = Attempt(
        model="m",
        outcome="rate_limited",
        usage=TokenUsage(prompt_tokens=10, completion_tokens=5),
        cost_usd=Decimal("0.01"),
    )
    llm = FakeLLM({LLMTask.PLAN: [LLMError("rate limited", attempts=(attempt,))]})

    out = await LlmOnlyBaseline(llm=llm).investigate(ALERT)

    assert out.hypotheses == ()
    assert out.error is not None
    assert "rate limited" in out.error
    assert out.usage.total_tokens == 15
    assert out.cost_usd == Decimal("0.01")
