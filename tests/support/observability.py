"""Fake Prometheus, Loki and Alertmanager for the Observability MCP server's tests.

Responses are recorded from the demo stack (tests/fixtures/observability/*.json) and served by
an httpx.MockTransport, so the server's real HTTP code runs with no network.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from incidentpilot.mcp_servers.observability import (
    ObservabilityBackends,
    ObservabilityLimits,
    build_server,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "observability"
PROM = "http://prometheus.test"
LOKI = "http://loki.test"
AM = "http://alertmanager.test"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@dataclass
class FakeBackends:
    """Answers by path; records every request so tests can check what was sent."""

    prometheus: Any = field(default_factory=lambda: fixture("prometheus_query_range.json"))
    loki: Any = field(default_factory=lambda: fixture("loki_query_range.json"))
    alerts: Any = field(default_factory=lambda: fixture("alertmanager_alerts.json"))
    status: int = 200
    requests: list[httpx.Request] = field(default_factory=list)
    fail_with: Callable[[httpx.Request], httpx.Response] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_with is not None:
            return self.fail_with(request)
        path = request.url.path
        if path == "/api/v1/query_range":
            return httpx.Response(self.status, json=self.prometheus)
        if path == "/loki/api/v1/query_range":
            return httpx.Response(self.status, json=self.loki)
        if path == "/api/v2/alerts":
            return httpx.Response(self.status, json=self.alerts)
        return httpx.Response(404, json={"status": "error", "error": "not found"})

    def backends(self, http: httpx.AsyncClient) -> ObservabilityBackends:
        return ObservabilityBackends.over(http, PROM, LOKI, AM)


def make_server(fake: FakeBackends, http: httpx.AsyncClient, **limits: Any) -> Any:
    return build_server(fake.backends(http), ObservabilityLimits(**limits))


def mock_http(fake: FakeBackends) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
