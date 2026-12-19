"""LogsAgent: what the service logged around the alert, errors first."""

from __future__ import annotations

import json
from typing import ClassVar

from pydantic import JsonValue

from incidentpilot.agents.base import AgentTask, InvestigatorAgent, ToolCalls, evidence_entry
from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.logmining import LogLine, LogTemplate, mine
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

EXAMPLES_PER_TEMPLATE = 2
"""Real log lines a template entry lets the model cite: its first and its last."""


def template_entry(template: LogTemplate, examples: list[Evidence]) -> dict[str, JsonValue]:
    """One entry for a whole pattern: its first real line, with how often and when it was
    logged and another line to cite. A pattern seen once is shown as the line itself."""
    first = examples[0]
    if template.count == 1:
        return evidence_entry(first)
    others = ", ".join(e.id for e in examples[1:] if e.id is not None)
    note = (
        f"[{template.count} lines like this from {template.first_at.isoformat()} to "
        f"{template.last_at.isoformat()}; pattern: {template.template}"
        + (f"; also cite {others}" if others else "")
        + "] "
    )
    return evidence_entry(first, note + first.summary)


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

    def present(
        self, evidence: list[Evidence], chars: int
    ) -> tuple[list[dict[str, JsonValue]], list[Evidence]]:
        """With log_templates on (v2): one entry per log pattern instead of one per line, so a
        pattern logged 50 times costs one line's worth of prompt. Citable: each entry's
        example lines, all real (ADR-0033)."""
        if not self.deps.log_templates:
            return super().present(evidence, chars)
        by_id = {e.id: e for e in evidence if e.id is not None}
        lines = [LogLine(id=i, at=e.observed_at, text=e.summary) for i, e in by_id.items()]
        entries: list[dict[str, JsonValue]] = []
        shown: list[Evidence] = []
        for template in mine(lines):
            examples = [by_id[i] for i in template.examples(EXAMPLES_PER_TEMPLATE)]
            entry = template_entry(template, examples)
            size = len(json.dumps(entry))
            if size > chars:
                continue
            entries.append(entry)
            shown.extend(examples)
            chars -= size
            if len(entries) >= self.deps.max_evidence:
                break
        return entries, shown
