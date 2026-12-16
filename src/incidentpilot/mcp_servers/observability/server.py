"""The Observability MCP server: query_metrics, search_logs and list_alerts.

Every item carries a stable citation id, results are capped (``truncated`` says when), and
backend failures come back as MCP tool errors with a message the agent can act on.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from incidentpilot.mcp_servers.common import TimeRangeError, check_range, citation_id, clip
from incidentpilot.mcp_servers.observability.backends import BackendError, ObservabilityBackends
from incidentpilot.mcp_servers.observability.schemas import (
    AlertItem,
    AlertsResult,
    LogLine,
    LogsResult,
    MetricPoint,
    MetricSeries,
    MetricsResult,
)
from incidentpilot.mcp_servers.observability.settings import ObservabilityLimits

SERVER_NAME = "incidentpilot-observability"

Start = Annotated[datetime, Field(description="Range start, ISO 8601 with a timezone.")]
End = Annotated[datetime, Field(description="Range end, ISO 8601 with a timezone.")]


def _finite(value: str) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None


def _labels_text(labels: dict[str, str]) -> str:
    inner = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    return "{" + inner + "}"


def metric_series(
    raw: dict[str, Any], promql: str, start: datetime, end: datetime, step_s: float, keep: int
) -> tuple[MetricSeries, bool]:
    """Turn one Prometheus matrix series into a cited, capped item; say whether it was cut."""
    labels = {str(k): str(v) for k, v in raw.get("metric", {}).items()}
    points = [
        MetricPoint(at=datetime.fromtimestamp(float(t), UTC), value=_finite(v))
        for t, v in raw.get("values", [])
    ]
    values = [p.value for p in points if p.value is not None]
    kept = points[-keep:]
    observed_at = points[-1].at if points else end
    stats = {
        "last": points[-1].value if points else None,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "mean": sum(values) / len(values) if values else None,
    }
    shown = ", ".join(f"{k} {v:.4g}" for k, v in stats.items() if v is not None) or "no values"
    series = MetricSeries(
        citation_id=citation_id(
            "metric", promql, labels, start.isoformat(), end.isoformat(), step_s
        ),
        observed_at=observed_at,
        summary=f"{_labels_text(labels)}: {shown} over {len(points)} points",
        labels=labels,
        points=kept,
        point_count=len(points),
        **stats,
    )
    return series, len(kept) < len(points)


def log_lines(
    streams: list[dict[str, Any]], limit: int, max_chars: int
) -> tuple[list[LogLine], int, bool]:
    """Newest-first cited lines from Loki streams, at most ``limit``; also total and cut flag."""
    found: list[tuple[int, dict[str, str], str]] = []
    for stream in streams:
        labels = {str(k): str(v) for k, v in stream.get("stream", {}).items()}
        found.extend((int(ns), labels, str(line)) for ns, line, *_ in stream.get("values", []))
    found.sort(key=lambda entry: entry[0], reverse=True)
    lines: list[LogLine] = []
    clipped = False
    for ns, labels, line in found[:limit]:
        text, cut = clip(line, max_chars)
        clipped = clipped or cut
        lines.append(
            LogLine(
                citation_id=citation_id("log", labels, ns, line),
                observed_at=datetime.fromtimestamp(ns / 1_000_000_000, UTC),
                summary=f"{labels.get('service', '?')}: {text}",
                labels=labels,
                line=text,
                level=labels.get("level"),
            )
        )
    return lines, len(found), clipped or len(found) > limit


def alert_item(raw: dict[str, Any]) -> AlertItem:
    labels = {str(k): str(v) for k, v in raw.get("labels", {}).items()}
    annotations = {str(k): str(v) for k, v in raw.get("annotations", {}).items()}
    starts_at = datetime.fromisoformat(str(raw["startsAt"]))
    fingerprint = str(raw.get("fingerprint", ""))
    name = labels.get("alertname", "unknown")
    state = str(raw.get("status", {}).get("state", "active"))
    summary = annotations.get("summary") or annotations.get("description") or name
    return AlertItem(
        citation_id=citation_id("alert", fingerprint, starts_at.isoformat()),
        observed_at=starts_at,
        summary=f"{name} ({labels.get('severity', 'unknown')}): {summary}",
        name=name,
        service=labels.get("service"),
        severity=labels.get("severity"),
        state=state,
        fingerprint=fingerprint,
        starts_at=starts_at,
        labels=labels,
        annotations=annotations,
    )


def build_server(backends: ObservabilityBackends, limits: ObservabilityLimits) -> MCPServer:
    """An MCP server whose tools read from the given backends."""
    server = MCPServer(
        SERVER_NAME,
        instructions=(
            "Read-only access to the demo's metrics (Prometheus), logs (Loki) and firing alerts "
            "(Alertmanager). Cite items by their citation_id."
        ),
    )
    max_span = timedelta(hours=limits.max_range_hours)

    def checked(start: datetime, end: datetime) -> None:
        try:
            check_range(start, end, max_span)
        except TimeRangeError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool()
    async def query_metrics(
        promql: Annotated[str, Field(min_length=1, description="PromQL expression.")],
        start: Start,
        end: End,
        step_s: Annotated[float, Field(gt=0, description="Resolution in seconds.")] = 15.0,
    ) -> MetricsResult:
        """Run a PromQL range query. Returns one cited item per series (at most max_series),
        each with its latest points and last/min/max/mean."""
        checked(start, end)
        step_s = max(step_s, limits.min_step_s)
        try:
            raw = await backends.prometheus.query_range(promql, start, end, step_s)
        except BackendError as exc:
            raise ToolError(str(exc)) from exc
        built = [
            metric_series(s, promql, start, end, step_s, limits.max_points)
            for s in raw[: limits.max_series]
        ]
        return MetricsResult(
            source="prometheus",
            query=promql,
            items=[series for series, _ in built],
            step_s=step_s,
            total=len(raw),
            truncated=len(raw) > limits.max_series or any(cut for _, cut in built),
        )

    @server.tool()
    async def search_logs(
        logql: Annotated[str, Field(min_length=1, description='LogQL, e.g. {service="orders"}.')],
        start: Start,
        end: End,
        limit: Annotated[int, Field(ge=1, description="Most lines to return, newest first.")] = 50,
    ) -> LogsResult:
        """Search logs with LogQL. Returns cited lines, newest first (at most max_log_lines)."""
        checked(start, end)
        limit = min(limit, limits.max_log_lines)
        try:
            # One extra line tells us whether more matched than we return.
            streams = await backends.loki.query_range(logql, start, end, limit + 1)
        except BackendError as exc:
            raise ToolError(str(exc)) from exc
        lines, total, truncated = log_lines(streams, limit, limits.max_line_chars)
        return LogsResult(source="loki", query=logql, items=lines, total=total, truncated=truncated)

    @server.tool()
    async def list_alerts() -> AlertsResult:
        """List alerts that are firing now (not silenced or inhibited), newest first."""
        try:
            raw = await backends.alertmanager.active_alerts()
        except BackendError as exc:
            raise ToolError(str(exc)) from exc
        alerts = sorted((alert_item(a) for a in raw), key=lambda a: a.starts_at, reverse=True)
        return AlertsResult(
            source="alertmanager",
            query="active alerts",
            items=alerts[: limits.max_alerts],
            total=len(alerts),
            truncated=len(alerts) > limits.max_alerts,
        )

    return server
