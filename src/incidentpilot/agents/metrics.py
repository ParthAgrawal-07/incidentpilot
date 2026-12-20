"""MetricsAgent: what the service's error rate, latency, memory, health, database queries and
calls to other services did around the alert."""

from __future__ import annotations

from typing import ClassVar

from incidentpilot.agents.base import AgentTask, InvestigatorAgent, ToolCalls
from incidentpilot.domain.plan import StepKind


def _label(value: str) -> str:
    """Quote a value for a PromQL label matcher."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def metric_queries(service: str) -> tuple[str, ...]:
    """The RED and saturation queries asked for every service (golden signals), then the
    database and dependency queries that separate one kind of fault from another."""
    s = f'service="{_label(service)}"'
    return (
        f'sum(rate(http_requests_total{{{s},status=~"5.."}}[1m]))'
        f" / sum(rate(http_requests_total{{{s}}}[1m]))",
        "histogram_quantile(0.95, sum by (le) "
        f"(rate(http_request_duration_seconds_bucket{{{s}}}[1m])))",
        f"process_resident_memory_bytes{{{s}}}",
        f"up{{{s}}}",
        # Signals that tell kinds of fault apart (ADR-0043): slow database queries point at the
        # database, calls that time out at the network, calls that fail at a dependency.
        "histogram_quantile(0.95, sum by (le) "
        f"(rate(db_query_duration_seconds_bucket{{{s}}}[1m])))",
        f"sum by (target, reason) (rate(dependency_errors_total{{{s}}}[1m]))",
    )


class MetricsAgent(InvestigatorAgent):
    kind: ClassVar[StepKind] = StepKind.METRICS
    tools: ClassVar[frozenset[str]] = frozenset({"query_metrics"})

    async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
        await tools.batch(
            "query_metrics",
            [
                {
                    "promql": promql,
                    "start": task.start.isoformat(),
                    "end": task.end.isoformat(),
                    "step_s": 15,
                    "around": task.alert.starts_at.isoformat(),
                }
                for promql in metric_queries(task.service)
            ],
        )
