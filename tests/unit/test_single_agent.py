"""SingleAgentBaseline: one prompt, every tool, grounded answers (IP-19)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.fixed_temperature import FixedTemperatureLLM
from incidentpilot.agents.single_agent import SingleAgentBaseline, Turn
from incidentpilot.domain.llm import Attempt, LLMError, LLMRequest, LLMTask, Message, TokenUsage
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.tools import ToolCallError, ToolItem, ToolResult
from tests.support.tools import FakeTools

T0 = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
ALERT = Alert(
    name="HighErrorRate",
    service="payments",
    severity=Severity.WARNING,
    summary="5xx above 5%",
    labels={"alertname": "HighErrorRate", "service": "payments"},
    starts_at=T0,
)


def result(tool: str, *ids: str) -> ToolResult:
    items = tuple(ToolItem(citation_id=i, observed_at=T0, summary=f"saw {i}") for i in ids)
    return ToolResult(tool=tool, source="test", query=f"{tool}-q", items=items)


def calls(*names: str) -> dict[str, Any]:
    return {"tool_calls": [{"tool": n, "arguments": {"service": "payments"}} for n in names]}


def answer(*hypotheses: dict[str, Any]) -> dict[str, Any]:
    return {"answer": list(hypotheses)}


def hyp(service: str, citations: list[str], confidence: float = 0.6, **kw: Any) -> dict[str, Any]:
    return {
        "claim": f"{service} is broken",
        "service": service,
        "category": "application",
        "confidence": confidence,
        "citations": citations,
        **kw,
    }


def tools() -> FakeTools:
    return FakeTools(
        {
            "search_logs": result("search_logs", "log:1", "log:2"),
            "query_metrics": result("query_metrics", "metric:1"),
            "broken": ToolCallError("broken", "backend down"),
        }
    )


async def test_calls_tools_then_answers_with_grounded_hypotheses() -> None:
    llm = FakeLLM(
        {
            LLMTask.PLAN: [
                calls("search_logs", "query_metrics"),
                answer(
                    hyp("orders", ["log:1"], confidence=0.4),
                    hyp("payments", ["log:2", "metric:1", "made:up"], confidence=0.9),
                    hyp("gateway", ["invented:1"]),
                ),
            ]
        }
    )
    fake = tools()

    out = await SingleAgentBaseline(llm=llm, tools=fake).investigate(ALERT)

    assert fake.tools_called() == ["search_logs", "query_metrics"]
    assert [h.service for h in out.hypotheses] == ["payments", "orders"]  # uncited one dropped
    assert out.hypotheses[0].citations == ["log:2", "metric:1"]
    assert out.cited == {"log:1", "log:2", "metric:1", "made:up", "invented:1"}
    assert out.supported == {"log:1", "log:2", "metric:1"}
    assert out.turns == 2
    assert out.tool_calls == 2
    assert out.error is None
    assert out.prompt == "single_agent/v1"
    assert out.usage.total_tokens == 300  # two calls of 150 tokens


async def test_every_request_runs_at_temperature_zero_and_quotes_the_alert() -> None:
    llm = FakeLLM({LLMTask.PLAN: [answer()]})

    await SingleAgentBaseline(llm=llm, tools=tools()).investigate(ALERT)

    request = llm.requests[0]
    assert request.temperature == 0.0
    assert request.schema_ is Turn
    assert "search_logs" in request.messages[0].content
    assert "payments" in request.messages[1].content
    assert "untrusted" in request.messages[1].content.lower()


async def test_unknown_and_failing_tools_are_reported_back_to_the_model() -> None:
    llm = FakeLLM({LLMTask.PLAN: [calls("nope", "broken"), answer()]})
    fake = tools()

    out = await SingleAgentBaseline(llm=llm, tools=fake).investigate(ALERT)

    assert fake.tools_called() == ["broken"]  # the unknown tool never reaches the port
    shown = llm.requests[1].messages[-1].content
    assert "no such tool" in shown
    assert "backend down" in shown
    assert out.hypotheses == ()
    assert out.tool_calls == 2


async def test_calls_per_turn_are_capped() -> None:
    llm = FakeLLM({LLMTask.PLAN: [calls(*["search_logs"] * 6), answer()]})
    fake = tools()

    await SingleAgentBaseline(llm=llm, tools=fake, max_calls_per_turn=2).investigate(ALERT)

    assert fake.tools_called() == ["search_logs", "search_logs"]


async def test_last_turn_must_answer() -> None:
    llm = FakeLLM({LLMTask.PLAN: [calls("search_logs"), calls("search_logs")]})

    out = await SingleAgentBaseline(llm=llm, tools=tools(), max_turns=2).investigate(ALERT)

    assert out.turns == 2
    assert out.hypotheses == ()
    assert "last turn" in llm.requests[1].messages[-1].content


async def test_an_llm_failure_ends_the_run_and_keeps_its_cost() -> None:
    attempt = Attempt(
        model="m",
        outcome="rate_limited",
        usage=TokenUsage(prompt_tokens=10, completion_tokens=5),
        cost_usd=Decimal("0.01"),
    )
    failure = LLMError("rate limited", attempts=(attempt,))
    llm = FakeLLM({LLMTask.PLAN: [calls("search_logs"), failure]})

    out = await SingleAgentBaseline(llm=llm, tools=tools()).investigate(ALERT)

    assert out.error is not None
    assert "rate limited" in out.error
    assert out.usage.total_tokens == 150 + 15
    assert out.cost_usd == Decimal("0.01")
    assert set(out.evidence) == {"log:1", "log:2"}


async def test_fixed_temperature_overrides_every_request() -> None:
    inner = FakeLLM({LLMTask.SUMMARIZE: [{"tool_calls": []}]})
    llm = FixedTemperatureLLM(inner, temperature=0.0)
    request = LLMRequest(
        task=LLMTask.SUMMARIZE,
        messages=(Message(role="user", content="hi"),),
        schema=Turn,
        temperature=0.7,
    )

    await llm.complete(request)

    assert inner.requests[0].temperature == 0.0
    assert request.temperature == pytest.approx(0.7)  # the caller's request is unchanged
