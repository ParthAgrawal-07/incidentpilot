"""Output schemas of the observability tools. MCP clients see them as JSON Schema."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.mcp_servers.common import CitedItem, CitedResult


class MetricPoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    value: float | None = Field(description="None for NaN or infinite samples.")


class MetricSeries(CitedItem):
    """One time series of a PromQL range query. Cite it as ``metric:<hash>``."""

    labels: dict[str, str]
    points: list[MetricPoint] = Field(description="The latest points, oldest first.")
    point_count: int = Field(ge=0, description="Points before capping.")
    last: float | None
    min: float | None
    max: float | None
    mean: float | None
    text: str | None = Field(
        default=None,
        description="With around: the value before that time, at it and the peak after it.",
    )


class MetricsResult(CitedResult):
    items: list[MetricSeries]
    step_s: float


class LogLine(CitedItem):
    """One log line. Cite it as ``log:<hash>``."""

    labels: dict[str, str]
    line: str
    level: str | None = None
    text: str | None = Field(
        default=None,
        description="With context: this line and the ones its service logged just before it.",
    )


class LogsResult(CitedResult):
    items: list[LogLine] = Field(description="Newest first.")


class AlertItem(CitedItem):
    """One firing alert. Cite it as ``alert:<hash>``."""

    name: str
    service: str | None
    severity: str | None
    state: str
    fingerprint: str
    starts_at: datetime
    labels: dict[str, str]
    annotations: dict[str, str]


class AlertsResult(CitedResult):
    items: list[AlertItem]
