"""System test: the Observability MCP server, started as a child process, sees a real fault.

It injects errors into payments, drives traffic through the gateway, and asks the three tools
what happened, through the same McpToolPort the agents use (IP-10, ADR-0012).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import JsonValue

from incidentpilot.adapters.mcp import McpToolPort, stdio_server
from incidentpilot.domain.tools import ToolCallError, ToolItem, ToolResult
from tests.support.stack import StackUrls


def _labels(item: ToolItem) -> dict[str, JsonValue]:
    labels = item.data["labels"]
    assert isinstance(labels, dict)
    return labels


def _rising(item: ToolItem) -> bool:
    last = item.data["last"]
    return isinstance(last, int | float) and last > 0


ERRORS = 'sum by (service) (rate(http_requests_total{job="demo", status=~"5.."}[1m]))'


async def _eventually(
    ask: Callable[[], Awaitable[ToolResult]],
    good: Callable[[ToolResult], bool],
    timeout_s: float,
    what: str,
) -> ToolResult:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        try:
            result = await ask()
            if good(result):
                return result
        except ToolCallError:
            pass
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out after {timeout_s:.0f}s waiting for: {what}")
        await asyncio.sleep(3)


async def test_tools_cite_an_injected_fault(stack: StackUrls, http: httpx.Client) -> None:
    fault = {"type": "error_rate", "params": {"rate": 1.0}, "duration_s": 300}
    assert http.post(f"{stack.payments}/inject-fault", json=fault).status_code == 200
    trace_id = uuid.uuid4().hex
    started = datetime.now(UTC) - timedelta(seconds=5)

    async def traffic() -> None:
        async with httpx.AsyncClient(timeout=10) as client:
            for _ in range(150):
                await client.get(f"{stack.gateway}/checkout", headers={"X-Trace-Id": trace_id})
                await asyncio.sleep(1)

    target = stdio_server(
        "incidentpilot.mcp_servers.observability",
        {
            "INCIDENTPILOT_OBS_PROMETHEUS_URL": stack.prometheus,
            "INCIDENTPILOT_OBS_LOKI_URL": stack.loki,
            "INCIDENTPILOT_OBS_ALERTMANAGER_URL": stack.alertmanager,
        },
    )
    load = asyncio.create_task(traffic())
    try:
        async with McpToolPort.connect([target]) as port:

            def window() -> dict[str, str]:
                return {"start": started.isoformat(), "end": datetime.now(UTC).isoformat()}

            logs = await _eventually(
                lambda: port.call(
                    "search_logs",
                    {"logql": f'{{service="payments"}} |= "{trace_id}"', **window()},
                ),
                lambda r: len(r.items) > 0,
                timeout_s=90,
                what="payments error logs with our trace id in Loki",
            )
            assert all(item.citation_id.startswith("log:") for item in logs.items)
            assert all(_labels(item)["service"] == "payments" for item in logs.items)

            metrics = await _eventually(
                lambda: port.call("query_metrics", {"promql": ERRORS, **window()}),
                lambda r: any(
                    _labels(i) == {"service": "payments"} and _rising(i) for i in r.items
                ),
                timeout_s=120,
                what="a payments 5xx rate above zero in Prometheus",
            )
            assert all(item.citation_id.startswith("metric:") for item in metrics.items)

            alerts = await _eventually(
                lambda: port.call("list_alerts", {}),
                lambda r: any(
                    i.data["name"] == "HighErrorRate" and i.data["service"] == "payments"
                    for i in r.items
                ),
                timeout_s=180,
                what="HighErrorRate for payments in Alertmanager",
            )
            evidence = alerts.evidence()
            assert {e.id for e in evidence} == alerts.citation_ids()
            assert all(e.source == "alertmanager" for e in evidence)
    finally:
        load.cancel()
