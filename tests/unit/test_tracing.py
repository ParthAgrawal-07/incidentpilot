"""OpenTelemetry spans (IP-21, ADR-0023), recorded in memory: no collector, no network."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from pydantic import BaseModel, SecretStr

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.tracing import RunIdGenerator, tracer_provider, tracing
from incidentpilot.bootstrap import create_api
from incidentpilot.config import Settings
from incidentpilot.domain.llm import (
    Attempt,
    LLMError,
    LLMRequest,
    LLMTask,
    Message,
    ModelPrice,
    TokenUsage,
)
from incidentpilot.orchestrator.tracing import (
    TracedLLMClient,
    TracedTools,
    run_span,
    tracer,
    use_tracer_provider,
)
from tests.support.tools import FakeTools
from tests.unit.test_api_runtime import LOGS, SECRET, STARTS, answer


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = tracer_provider("test", SimpleSpanProcessor(exporter))
    use_tracer_provider(provider)
    try:
        yield exporter
    finally:
        use_tracer_provider(None)
        provider.shutdown()


def by_name(spans: tuple[ReadableSpan, ...]) -> dict[str, ReadableSpan]:
    return {s.name: s for s in spans}


def parent_of(span: ReadableSpan, spans: tuple[ReadableSpan, ...]) -> ReadableSpan | None:
    if span.parent is None:
        return None
    return next(s for s in spans if s.context.span_id == span.parent.span_id)


class Echo(BaseModel):
    text: str


def request(prompt: str | None = "logs/v2") -> LLMRequest[Echo]:
    return LLMRequest(
        task=LLMTask.SUMMARIZE,
        messages=(Message(role="user", content="hi"),),
        schema=Echo,
        prompt=prompt,
    )


async def run_one_alert() -> tuple[str, dict[str, Any]]:
    settings = Settings(webhook_secret=SecretStr(SECRET), _env_file=None)
    usage = TokenUsage(prompt_tokens=100, completion_tokens=50)
    price = ModelPrice(input_per_mtok=Decimal("0.15"), output_per_mtok=Decimal("0.60"))
    llm = FakeLLM(responder=answer, model="groq-test", usage=usage, price=price)
    api = create_api(settings, llm=llm, tools=FakeTools({"search_logs": LOGS}))
    body = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "HighErrorRate", "service": "payments"},
                "startsAt": STARTS.isoformat(),
                "fingerprint": "trace-fp",
            }
        ],
    }
    async with api.router.lifespan_context(api):
        transport = httpx.ASGITransport(app=api)
        async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
            hook = await client.post(
                "/v1/webhooks/alertmanager",
                content=json.dumps(body),
                headers={"Authorization": f"Bearer {SECRET}", "content-type": "application/json"},
            )
            run_id: str = hook.json()["alerts"][0]["run_id"]
            report: dict[str, Any] = {}
            for _ in range(200):
                report = (await client.get(f"/v1/runs/{run_id}/report")).json()
                if report["complete"]:
                    break
                await asyncio.sleep(0.02)
    return run_id, report


async def test_a_run_is_one_trace_with_a_span_per_step_agent_tool_and_llm_call(
    spans: InMemorySpanExporter,
) -> None:
    run_id, report = await run_one_alert()
    # the API's own request spans are separate traces (ADR-0053)
    finished = tuple(s for s in spans.get_finished_spans() if s.kind is not SpanKind.SERVER)
    named = by_name(finished)

    assert report["status"] == "succeeded", report
    assert report["trace_id"] == UUID(run_id).hex
    assert {s.context.trace_id for s in finished} == {UUID(run_id).int}
    assert {
        "step plan",
        "llm plan",
        "step logs-payments",
        "agent logs",
        "tool search_logs",
        "llm summarize",
        "step critic",
        "agent critic",
        "llm critique",
    } <= set(named)

    # every step is a root of the run's trace, planning too; the rest hang below them
    for root in ("step plan", "step logs-payments", "step critic"):
        assert named[root].parent is None
        assert named[root].attributes is not None
        assert named[root].attributes["incidentpilot.run_id"] == run_id
    assert parent_of(named["llm plan"], finished) is named["step plan"]
    assert parent_of(named["agent logs"], finished) is named["step logs-payments"]
    assert parent_of(named["tool search_logs"], finished) is named["agent logs"]
    assert parent_of(named["llm summarize"], finished) is named["agent logs"]
    assert parent_of(named["llm critique"], finished) is named["agent critic"]


async def test_llm_spans_carry_model_prompt_tokens_and_cost(spans: InMemorySpanExporter) -> None:
    await run_one_alert()
    named = by_name(spans.get_finished_spans())

    attrs = named["llm summarize"].attributes
    assert attrs is not None
    assert attrs["gen_ai.request.model"] == "groq-test"
    assert attrs["gen_ai.response.model"] == "groq-test"
    assert attrs["incidentpilot.prompt"] == "logs/v2"
    assert attrs["gen_ai.usage.input_tokens"] == 100
    assert attrs["gen_ai.usage.output_tokens"] == 50
    assert attrs["incidentpilot.llm.total_tokens"] == 150
    assert attrs["incidentpilot.llm.cost_usd"] == pytest.approx(0.000045)
    assert attrs["incidentpilot.llm.attempts"] == 1
    plan = named["llm plan"].attributes
    critique = named["llm critique"].attributes
    assert plan is not None
    assert critique is not None
    assert str(plan["incidentpilot.prompt"]).startswith("planner/v")
    assert str(critique["incidentpilot.prompt"]).startswith("critic/v")


async def test_step_and_tool_spans_say_what_ran(spans: InMemorySpanExporter) -> None:
    await run_one_alert()
    named = by_name(spans.get_finished_spans())

    step = named["step logs-payments"].attributes
    tool = named["tool search_logs"].attributes
    agent = named["agent logs"].attributes
    assert step is not None
    assert tool is not None
    assert agent is not None
    assert step["incidentpilot.action"] == "logs_agent"
    assert step["incidentpilot.attempt"] == 1
    assert step["incidentpilot.findings"] == 1
    assert tool["incidentpilot.tool.source"] == "loki"
    assert tool["incidentpilot.tool.items"] == 1
    assert agent["incidentpilot.prompt"] == "logs/v2"
    assert agent["incidentpilot.evidence"] == 1


async def test_a_failed_llm_call_keeps_what_it_spent(spans: InMemorySpanExporter) -> None:
    usage = TokenUsage(prompt_tokens=40)
    error = LLMError(
        "no model answered", attempts=(Attempt(model="m1", outcome="bad_output", usage=usage),)
    )
    llm = TracedLLMClient(FakeLLM({LLMTask.SUMMARIZE: [error]}))

    with pytest.raises(LLMError):
        await llm.complete(request())

    (span,) = spans.get_finished_spans()
    assert span.attributes is not None
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["gen_ai.request.model"] == "m1"
    assert span.attributes["gen_ai.usage.input_tokens"] == 40
    assert span.attributes["incidentpilot.llm.attempts"] == 1


async def test_a_request_without_a_prompt_has_no_prompt_attribute(
    spans: InMemorySpanExporter,
) -> None:
    llm = TracedLLMClient(FakeLLM({LLMTask.SUMMARIZE: [{"text": "ok"}]}))

    await llm.complete(request(prompt=None))

    (span,) = spans.get_finished_spans()
    assert span.attributes is not None
    assert "incidentpilot.prompt" not in span.attributes


async def test_a_failed_tool_call_is_an_error_span(spans: InMemorySpanExporter) -> None:
    tools = TracedTools(FakeTools({}))

    with pytest.raises(Exception, match="search_logs"):
        await tools.call("search_logs", {})

    (span,) = spans.get_finished_spans()
    assert span.name == "tool search_logs"
    assert span.status.status_code is StatusCode.ERROR


def test_run_spans_share_the_run_trace_and_other_spans_do_not(
    spans: InMemorySpanExporter,
) -> None:
    run_id = uuid4()
    with tracer().start_as_current_span("api request"):
        with run_span(run_id, "plan"):
            pass
        with run_span(run_id, "decision"):
            pass
    with tracer().start_as_current_span("unrelated"):
        pass

    named = by_name(spans.get_finished_spans())
    assert named["plan"].context.trace_id == run_id.int
    assert named["decision"].context.trace_id == run_id.int
    assert named["plan"].parent is None  # not a child of the API request that started it
    assert named["unrelated"].context.trace_id != run_id.int
    assert named["api request"].context.trace_id != run_id.int


def test_the_id_generator_is_random_outside_a_run() -> None:
    ids = RunIdGenerator()
    assert ids.generate_trace_id() != ids.generate_trace_id()


def test_without_an_endpoint_nothing_is_set_up() -> None:
    with tracing(None, "incidentpilot-api") as provider:
        assert provider is None


def test_with_an_endpoint_spans_go_to_an_sdk_provider_until_the_block_ends() -> None:
    with tracing("http://127.0.0.1:1", "incidentpilot-worker") as provider:
        assert isinstance(provider, TracerProvider)
        assert provider.resource.attributes["service.name"] == "incidentpilot-worker"
        assert tracer() is not None
