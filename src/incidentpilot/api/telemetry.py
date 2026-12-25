"""What every request leaves behind (ADR-0053): a duration, a span and one log line.

Durations go into a histogram by route, which Prometheus reads from ``GET /metrics`` to work out
the p95. Routes are templates such as ``/v1/runs/{run_id}``, so there are only as many series as
routes. The live event stream lasts as long as a run and is left out of the durations, and
health checks and scrapes are left out altogether. No address, query or header is recorded.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from opentelemetry.trace import SpanKind, StatusCode
from prometheus_client import CollectorRegistry, Histogram, ProcessCollector, generate_latest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from incidentpilot.orchestrator.tracing import tracer

logger = logging.getLogger("incidentpilot.request")

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
QUIET = frozenset({"/healthz", "/readyz", "/metrics"})
STREAMS = frozenset({"/v1/runs/{run_id}/events"})
SERVER_ERROR = 500


class RequestMetrics:
    """One registry per app, so tests can build many apps in one process."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        ProcessCollector(namespace="incidentpilot", registry=self.registry)
        self.duration = Histogram(
            "incidentpilot_http_request_duration_seconds",
            "Time from a request's arrival to the end of its answer.",
            ["method", "route", "status"],
            buckets=BUCKETS,
            registry=self.registry,
        )

    def text(self) -> str:
        return generate_latest(self.registry).decode()


class TelemetryMiddleware:
    """Outermost, so it also sees requests that a limit refused."""

    def __init__(
        self,
        app: ASGIApp,
        metrics: RequestMetrics,
        monotonic: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._app = app
        self._metrics = metrics
        self._monotonic = monotonic

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in QUIET:
            await self._app(scope, receive, send)
            return
        status = SERVER_ERROR  # what a request that ends in an exception answers

        async def watched(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        method = scope["method"]
        begun = self._monotonic()
        with tracer().start_as_current_span(
            method, kind=SpanKind.SERVER, attributes={"http.request.method": method}
        ) as span:
            try:
                await self._app(scope, receive, watched)
            finally:
                took = self._monotonic() - begun
                route = _route(scope)
                span.update_name(f"{method} {route}")
                span.set_attribute("http.route", route)
                span.set_attribute("http.response.status_code", status)
                if status >= SERVER_ERROR:
                    span.set_status(StatusCode.ERROR)
                if route not in STREAMS:
                    self._metrics.duration.labels(method, route, str(status)).observe(took)
                fields = {"method": method, "route": route, "status": status}
                logger.info(
                    "%s %s %d",
                    method,
                    route,
                    status,
                    extra={**fields, "duration_ms": round(took * 1000, 1)},
                )


def _route(scope: Scope) -> str:
    """The route's template; one name for everything no route took, whatever its path."""
    return str(getattr(scope.get("route"), "path", "unmatched"))
