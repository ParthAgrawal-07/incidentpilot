"""OpenTelemetry SDK setup: spans go to an OTLP/HTTP collector such as Jaeger (IP-21, ADR-0023).

``incidentpilot.orchestrator.tracing`` creates the spans with the OpenTelemetry API only; this
module is the one place that knows about the SDK, the exporter and the id generator that puts
every top-level span of a run in the run's trace.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

from incidentpilot.orchestrator.tracing import current_run_trace_id, use_tracer_provider


class RunIdGenerator(RandomIdGenerator):
    """Random ids, except that a root span started inside ``run_span`` takes the run's trace id."""

    def generate_trace_id(self) -> int:
        run_trace = current_run_trace_id()
        return run_trace if run_trace is not None else super().generate_trace_id()


def tracer_provider(service_name: str, processor: SpanProcessor) -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}), id_generator=RunIdGenerator()
    )
    provider.add_span_processor(processor)
    return provider


@contextmanager
def tracing(endpoint: str | None, service_name: str) -> Iterator[TracerProvider | None]:
    """Export spans to the OTLP/HTTP collector at ``endpoint`` while the block runs, and flush
    them on exit. With no endpoint nothing is set up and every span stays a no-op."""
    if endpoint is None:
        yield None
        return
    provider = tracer_provider(
        service_name,
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces", timeout=5)
        ),
    )
    trace.set_tracer_provider(provider)
    use_tracer_provider(provider)
    try:
        yield provider
    finally:
        use_tracer_provider(None)
        provider.shutdown()
