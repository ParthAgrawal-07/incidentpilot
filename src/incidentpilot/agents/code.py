"""CodeAgent: what changed in the service before the alert, and what the runbook says."""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from incidentpilot.agents.base import AgentTask, InvestigatorAgent, ToolCalls
from incidentpilot.domain.plan import StepKind


class CodeAgent(InvestigatorAgent):
    kind: ClassVar[StepKind] = StepKind.CODE
    tools: ClassVar[frozenset[str]] = frozenset({"recent_commits", "show_diff", "search_runbooks"})
    lookback: ClassVar[timedelta] = timedelta(days=7)
    """How far before the alert to look for commits."""
    max_diffs: ClassVar[int] = 3
    """Diffs read for the newest commits; older ones are listed but not opened."""

    async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
        commits = await tools.call(
            "recent_commits",
            {"service": task.service, "since": (task.alert.starts_at - self.lookback).isoformat()},
        )
        if commits is not None:
            before_alert = [c for c in commits.items if c.observed_at <= task.alert.starts_at]
            newest = sorted(before_alert, key=lambda c: c.observed_at, reverse=True)
            await tools.batch(
                "show_diff",
                [
                    {"commit": sha}
                    for commit in newest[: self.max_diffs]
                    if isinstance(sha := commit.data.get("sha"), str) and sha
                ],
            )
        query = " ".join(part for part in (task.alert.name, task.service, task.question) if part)
        await tools.call("search_runbooks", {"query": query[:300]})
