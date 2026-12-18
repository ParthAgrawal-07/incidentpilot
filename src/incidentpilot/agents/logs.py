"""LogsAgent: what the service logged around the alert, errors first."""

from __future__ import annotations

from typing import ClassVar

from incidentpilot.agents.base import AgentTask, InvestigatorAgent, ToolCalls
from incidentpilot.domain.plan import StepKind


def _label(value: str) -> str:
    """Quote a value for a LogQL label matcher."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def log_queries(service: str) -> tuple[tuple[str, int], ...]:
    """(LogQL, line limit) pairs: lines logged at error level, then error words at any level."""
    s = f'service="{_label(service)}"'
    return (
        (f'{{{s}, level=~"error|warning|critical"}}', 50),
        (f'{{{s}}} |~ "(?i)(error|exception|timeout|refused)"', 30),
    )


CONTEXT_LINES = 3
"""Lines logged just before each of the newest matches, shown with it (IP-33)."""


class LogsAgent(InvestigatorAgent):
    kind: ClassVar[StepKind] = StepKind.LOGS
    tools: ClassVar[frozenset[str]] = frozenset({"search_logs"})

    async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
        await tools.batch(
            "search_logs",
            [
                {
                    "logql": logql,
                    "start": task.start.isoformat(),
                    "end": task.end.isoformat(),
                    "limit": limit,
                    "context": CONTEXT_LINES,
                }
                for logql, limit in log_queries(task.service)
            ],
        )
