"""Incident memory (IP-18, ADR-0019): what a resolved run leaves for later investigations.

When a run ends with a verified root cause, it is remembered as a ``PastIncident``. The
planner is shown the few most similar past incidents for a new alert, as quoted data.
An incident whose fix a person approved counts as human-confirmed (ADR-0026).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from incidentpilot.domain.fix import Decision
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.recurrence import Precedent
from incidentpilot.domain.review import RootCauseReport
from incidentpilot.domain.run import Run, RunStatus

RESOLVED = frozenset({RunStatus.SUCCEEDED, RunStatus.PARTIAL})
"""Run statuses whose report is final."""


class PastIncident(BaseModel):
    """A resolved incident, as much of it as helps the next investigation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, description="incident:<run id>, or a fixture's own id.")
    alert: str = Field(min_length=1)
    service: str = Field(min_length=1)
    summary: str = ""
    root_cause: str = Field(min_length=1)
    category: str | None = None
    provenance: Literal["critic", "human", "resolution"] = "critic"
    score: float = Field(default=0.0, description="How similar it is to the query, if found.")

    def precedent(self) -> Precedent:
        """The incident as a precedent the critic's report is compared with (ADR-0045)."""
        return Precedent(
            id=self.id,
            service=self.service,
            category=self.category,
            root_cause=self.root_cause[:500],
            provenance=self.provenance,
            score=self.score,
        )

    def search_text(self) -> str:
        """What a new alert is matched against."""
        return f"{self.summary}\nRoot cause: {self.root_cause}"


def alert_query(alert: Alert) -> str:
    """The query that finds incidents like this alert."""
    return f"{alert.name} on {alert.service}. {alert.summary}".strip()


def is_urgent(run: Run) -> bool:
    """Whether the run goes before the others: it investigates a critical alert (ADR-0069)."""
    alert = alert_of(run)
    return alert is not None and alert.severity is Severity.CRITICAL


def alert_of(run: Run) -> Alert | None:
    """The alert a run investigates, from its steps' inputs."""
    for step in run.graph.steps:
        raw = step.inputs.get("alert")
        if isinstance(raw, dict):
            try:
                return Alert.model_validate(raw)
            except ValidationError:
                return None
    return None


def report_of(run: Run) -> RootCauseReport | None:
    """The critic's report in a run, if one was written."""
    for state in run.steps.values():
        raw = state.output.get("report")
        if isinstance(raw, dict):
            try:
                return RootCauseReport.model_validate(raw)
            except ValidationError:
                return None
    return None


def past_incident(run: Run) -> PastIncident | None:
    """The run as a past incident, or None when it is not resolved with a verified root cause.

    Never a private run: the memory is shown to the planner of everyone's runs (ADR-0071)."""
    if run.status not in RESOLVED or run.private:
        return None
    alert, report = alert_of(run), report_of(run)
    if alert is None or report is None or report.root_cause is None:
        return None
    return PastIncident(
        id=f"incident:{run.id}",
        alert=alert.name,
        service=report.service or alert.service,
        summary=alert.summary,
        root_cause=report.root_cause,
        category=report.category.value if report.category else None,
        provenance="human"
        if run.approval is not None and run.approval.decision is Decision.APPROVED
        else "critic",
    )
