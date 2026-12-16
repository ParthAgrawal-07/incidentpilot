"""Where the observability backends are and how much one tool call may return."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ObservabilityLimits(BaseModel):
    """Caps that keep tool results small enough for an LLM prompt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_series: int = Field(default=20, ge=1, description="Metric series per call.")
    max_points: int = Field(default=60, ge=2, description="Points kept per series (latest).")
    max_log_lines: int = Field(default=100, ge=1, description="Upper bound on search_logs limit.")
    max_line_chars: int = Field(default=500, ge=20, description="Characters kept per log line.")
    max_alerts: int = Field(default=50, ge=1, description="Alerts per list_alerts call.")
    max_range_hours: float = Field(default=24.0, gt=0, description="Longest query time range.")
    min_step_s: float = Field(default=1.0, gt=0, description="Smallest PromQL step.")


class ObservabilitySettings(BaseSettings):
    """Process configuration from INCIDENTPILOT_OBS_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="INCIDENTPILOT_OBS_", extra="ignore")

    prometheus_url: str = "http://localhost:9090"
    loki_url: str = "http://localhost:3100"
    alertmanager_url: str = "http://localhost:9093"
    timeout_s: float = Field(default=10.0, gt=0)
    limits: ObservabilityLimits = ObservabilityLimits()
