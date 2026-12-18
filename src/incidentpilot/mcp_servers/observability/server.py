"""The Observability MCP server: query_metrics, search_logs and list_alerts.

Every item carries a stable citation id, results are capped (``truncated`` says when), and
backend failures come back as MCP tool errors with a message the agent can act on.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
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


def _at(point: MetricPoint) -> str:
    return f"{point.value:.4g} at {point.at:%H:%M:%S}Z"


def metric_trend(points: Sequence[MetricPoint], around: datetime) -> str | None:
    """The last value before ``around``, the first at or after it and the peak after it.

    Computed from every point, not only the ones kept, so a long range still shows the change.
    """
    known = [p for p in points if p.value is not None]
    before = [p for p in known if p.at < around]
    after = [p for p in known if p.at >= around]
    parts = [f"before {_at(before[-1])}"] if before else []
    if after:
        peak = max(after, key=lambda p: p.value or 0.0)
        parts += [f"at start {_at(after[0])}", f"peak {_at(peak)}"]
    if not parts:
        return None
    return f"Trend around {around:%H:%M:%S}Z: " + "; ".join(parts)


def metric_series(
    raw: dict[str, Any],
    promql: str,
    start: datetime,
    end: datetime,
    step_s: float,
    keep: int,
    around: datetime | None = None,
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
        text=metric_trend(points, around) if around is not None else None,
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


def _quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def context_text(line: LogLine, streams: list[dict[str, Any]], keep: int, max_chars: int) -> str:
    """The matched line and up to ``keep`` lines its service logged just before it, oldest
    first, one per line with its time."""
    found, _, _ = log_lines(streams, keep + 1, max_chars)
    # Match on time and text, not the citation id: the id covers the stream's labels, and an
    # unfiltered query can return the same line under other labels (e.g. detected_level).
    if (line.observed_at, line.line) not in {(f.observed_at, f.line) for f in found}:
        found = [*found[:keep], line]  # the window query missed it (clock rounding): add it
    ordered = sorted(found, key=lambda f: f.observed_at)
    return "\n".join(f"{f.observed_at:%H:%M:%S}Z {f.line}" for f in ordered)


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
        around: Annotated[
            datetime | None,
            Field(description="Incident start: adds each series' trend around it as text."),
        ] = None,
    ) -> MetricsResult:
        """Run a PromQL range query. Returns one cited item per series (at most max_series),
        each with its latest points and last/min/max/mean, and with ``around`` its trend."""
        checked(start, end)
        step_s = max(step_s, limits.min_step_s)
        try:
            raw = await backends.prometheus.query_range(promql, start, end, step_s)
        except BackendError as exc:
            raise ToolError(str(exc)) from exc
        built = [
            metric_series(s, promql, start, end, step_s, limits.max_points, around)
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
        context: Annotated[
            int,
            Field(ge=0, description="Lines logged just before each of the newest matches."),
        ] = 0,
    ) -> LogsResult:
        """Search logs with LogQL. Returns cited lines, newest first (at most max_log_lines).
        With ``context``, the newest matches also carry the lines their service logged just
        before them, as text."""
        checked(start, end)
        limit = min(limit, limits.max_log_lines)
        try:
            # One extra line tells us whether more matched than we return.
            streams = await backends.loki.query_range(logql, start, end, limit + 1)
        except BackendError as exc:
            raise ToolError(str(exc)) from exc
        lines, total, truncated = log_lines(streams, limit, limits.max_line_chars)
        if context:
            keep = min(context, limits.max_context_lines)
            head = lines[: limits.max_context_items]
            texts = await asyncio.gather(*(with_context(line, keep) for line in head))
            pairs = zip(head, texts, strict=True)
            lines = [ln.model_copy(update={"text": t}) for ln, t in pairs] + lines[len(head) :]
        return LogsResult(source="loki", query=logql, items=lines, total=total, truncated=truncated)

    async def with_context(line: LogLine, keep: int) -> str | None:
        """Best effort: a failed context query leaves the line without context."""
        service = line.labels.get("service")
        if not service:
            return None
        window = timedelta(seconds=limits.context_window_s)
        selector = f'{{service="{_quoted(service)}"}}'
        try:
            # Loki returns newest first, so ending just after the line gives the ones before it.
            streams = await backends.loki.query_range(
                selector,
                line.observed_at - window,
                line.observed_at + timedelta(microseconds=2),
                keep + 1,
            )
        except BackendError:
            return None
        return context_text(line, streams, keep, limits.max_line_chars)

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
