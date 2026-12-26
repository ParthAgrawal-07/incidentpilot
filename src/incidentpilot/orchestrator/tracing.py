"""OpenTelemetry spans for runs, steps, agents, tool calls and LLM calls (IP-21, ADR-0023).

Only the OpenTelemetry API is used here, so without a configured SDK every span is a no-op.
``incidentpilot.adapters.tracing`` sets the SDK up when INCIDENTPILOT_OTEL_ENDPOINT is set.

One trace per run: a run's trace id is its UUID (``Run.trace_id``). A run can be planned by the
API, worked by one or more workers and decided by a person later, so there is no single process
that could hold a root span open. Instead every top-level span of a run (``plan``, each
``step``, ``decision``) starts as a root inside ``run_trace(run_id)``, and the SDK's id
generator gives it the run's trace id. Spans below them (agent, tool, llm) inherit it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, Tracer, TracerProvider
from pydantic import BaseModel, JsonValue

from incidentpilot.domain.llm import LLMError, LLMRequest, LLMResponse, TokenUsage
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.tool_port import ToolPort
from incidentpilot.domain.tools import ToolResult, ToolSpec

TRACER_NAME = "incidentpilot"

_provider: TracerProvider | None = None
_run_trace_id: ContextVar[int | None] = ContextVar("incidentpilot_run_trace_id", default=None)
_run_id: ContextVar[UUID | None] = ContextVar("incidentpilot_run_id", default=None)


def use_tracer_provider(provider: TracerProvider | None) -> None:
    """Send this package's spans to ``provider`` (None: OpenTelemetry's global provider)."""
    global _provider
    _provider = provider


def tracer() -> Tracer:
    return trace.get_tracer(TRACER_NAME, tracer_provider=_provider)


def trace_id_of(run_id: UUID) -> int:
    """The OpenTelemetry trace id of a run: its UUID as a 128-bit number."""
    return run_id.int


def current_run_trace_id() -> int | None:
    """The trace id a new root span should take, if one is being started for a run."""
    return _run_trace_id.get()


def current_run_id() -> UUID | None:
    """The run this task is working on, for its log lines."""
    return _run_id.get()


@contextmanager
def working_on(run_id: UUID) -> Iterator[None]:
    """Marks everything inside, tasks it starts included, as work on this run."""
    token = _run_id.set(run_id)
    try:
        yield
    finally:
        _run_id.reset(token)


@contextmanager
def run_span(
    run_id: UUID, name: str, attributes: Mapping[str, str | int] | None = None
) -> Iterator[Span]:
    """A top-level span of a run, in the run's trace whatever span is current."""
    token = _run_trace_id.set(trace_id_of(run_id))
    try:
        with (
            working_on(run_id),
            tracer().start_as_current_span(
                name,
                context=Context(),  # a root: no parent from the API request or an earlier step
                attributes={"incidentpilot.run_id": str(run_id), **(attributes or {})},
            ) as span,
        ):
            yield span
    finally:
        _run_trace_id.reset(token)


@contextmanager
def agent_span(kind: str) -> Iterator[Span]:
    """The span of one agent's work inside a step. Set ``incidentpilot.prompt`` on it once known."""
    with tracer().start_as_current_span(
        f"agent {kind}", attributes={"incidentpilot.agent": kind}
    ) as span:
        yield span


def _record_usage(span: Span, usage: TokenUsage, cost_usd: float, attempts: int) -> None:
    span.set_attribute("gen_ai.usage.input_tokens", usage.prompt_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", usage.completion_tokens)
    span.set_attribute("incidentpilot.llm.cached_input_tokens", usage.cached_prompt_tokens)
    span.set_attribute("incidentpilot.llm.total_tokens", usage.total_tokens)
    span.set_attribute("incidentpilot.llm.cost_usd", cost_usd)
    span.set_attribute("incidentpilot.llm.attempts", attempts)


class TracedLLMClient:
    """An LLMClient that records each call as an ``llm <task>`` span.

    Attributes: the model that answered, the prompt that asked (``LLMRequest.prompt``), tokens in
    and out, cost in US dollars and the attempts it took. A failed call keeps what it spent.
    """

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        attributes: dict[str, str | int] = {
            "gen_ai.operation.name": "chat",
            "incidentpilot.llm.task": request.task.value,
            "gen_ai.request.max_tokens": request.max_tokens,
        }
        if request.prompt is not None:
            attributes["incidentpilot.prompt"] = request.prompt
        with tracer().start_as_current_span(
            f"llm {request.task.value}", attributes=attributes
        ) as span:
            try:
                response = await self._inner.complete(request)
            except LLMError as exc:
                _record_usage(span, exc.usage, float(exc.cost_usd), len(exc.attempts))
                if exc.attempts:
                    span.set_attribute("gen_ai.request.model", exc.attempts[0].model)
                raise
            span.set_attribute("gen_ai.request.model", response.attempts[0].model)
            span.set_attribute("gen_ai.response.model", response.model)
            span.set_attribute("incidentpilot.llm.fell_back", response.fell_back)
            _record_usage(span, response.usage, float(response.cost_usd), len(response.attempts))
            return response


class TracedTools:
    """A ToolPort that records each call as a ``tool <name>`` span."""

    def __init__(self, inner: ToolPort) -> None:
        self._inner = inner

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return await self._inner.list_tools()

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        with tracer().start_as_current_span(
            f"tool {tool}", attributes={"incidentpilot.tool": tool}
        ) as span:
            result = await self._inner.call(tool, arguments)
            span.set_attribute("incidentpilot.tool.source", result.source)
            span.set_attribute("incidentpilot.tool.items", len(result.items))
            span.set_attribute("incidentpilot.tool.truncated", result.truncated)
            return result
