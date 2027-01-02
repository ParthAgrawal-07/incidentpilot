"""What a finished investigation tells the team, outside IncidentPilot (ADR-0047).

When a run ends with a report, or stops to wait for a person to approve a fix, a ``RunNotice``
is built from it and handed to every configured ``Notifier`` (Slack, PagerDuty). It carries
only the report's own conclusion in plain words (ADR-0045) and a link back to the run page,
never the raw evidence: log lines can hold customer data, and a chat channel is a wider
audience than the run page.

Everything here is pure.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.memory import alert_of, report_of
from incidentpilot.domain.models import Severity
from incidentpilot.domain.run import Run, RunStatus

MAX_TEXT = 600
"""Longest text field a notice carries; chat and paging tools cut long ones badly."""


class NoticeKind(StrEnum):
    DIAGNOSED = "diagnosed"
    """The run named a root cause."""
    INCONCLUSIVE = "inconclusive"
    """The run finished but named no cause."""
    NEEDS_APPROVAL = "needs_approval"
    """A tested fix waits for a person."""
    FAILED = "failed"
    """The run could not finish."""


NOTIFIED = {
    RunStatus.SUCCEEDED,
    RunStatus.PARTIAL,
    RunStatus.WAITING_APPROVAL,
    RunStatus.FAILED,
}


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


class RunNotice(BaseModel):
    """One finished run, as the team hears about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    kind: NoticeKind
    alert_name: str
    alert_service: str
    severity: Severity
    dedup_key: str = Field(description="The same for every run about the same firing alert.")
    root_cause: str | None = None
    service: str | None = None
    category: str | None = None
    certainty: str | None = None
    confidence: float | None = None
    what_happened: str | None = None
    what_to_do: str | None = None
    seen_before: str | None = None
    reason: str | None = None
    url: str | None = None

    @property
    def headline(self) -> str:
        """One line that says what the notice is about."""
        where = f"{self.alert_name} on {self.alert_service}"
        if self.kind is NoticeKind.DIAGNOSED:
            return f"{where}: likely cause in {self.service} ({self.category or 'unknown'})"
        if self.kind is NoticeKind.NEEDS_APPROVAL:
            return f"{where}: a tested fix is waiting for approval"
        if self.kind is NoticeKind.FAILED:
            return f"{where}: the investigation could not finish"
        return f"{where}: no cause named, not enough evidence"


def run_url(base_url: str | None, run_id: str) -> str | None:
    """The run page's address, when the API's public address is known."""
    if not base_url:
        return None
    return f"{base_url.rstrip('/')}/ui?run={run_id}"


def notice_of(run: Run, base_url: str | None = None) -> RunNotice | None:
    """The notice for a run that has just stopped, or None when there is nothing to say.

    Never for a private run: the channel belongs to whoever runs the server (ADR-0071)."""
    if run.status not in NOTIFIED or run.private:
        return None
    alert = alert_of(run)
    if alert is None:
        return None
    report = report_of(run)
    if run.status is RunStatus.WAITING_APPROVAL:
        kind = NoticeKind.NEEDS_APPROVAL
    elif run.status is RunStatus.FAILED:
        kind = NoticeKind.FAILED
    elif report is not None and report.verified:
        kind = NoticeKind.DIAGNOSED
    else:
        kind = NoticeKind.INCONCLUSIVE
    plain = report.plain if report is not None else None
    return RunNotice(
        run_id=str(run.id),
        kind=kind,
        alert_name=alert.name,
        alert_service=alert.service,
        severity=alert.severity,
        dedup_key=f"incidentpilot:{alert.name}:{alert.service}:{alert.starts_at.isoformat()}",
        root_cause=_clip(report.root_cause) if report else None,
        service=report.service if report else None,
        category=report.category.value if report and report.category else None,
        certainty=report.certainty.value if report and report.certainty else None,
        confidence=report.confidence if report and report.verified else None,
        what_happened=_clip(plain.what_happened) if plain else None,
        what_to_do=_clip(plain.what_to_do) if plain else None,
        seen_before=_clip(plain.seen_before) if plain else None,
        reason=_clip(run.reason),
        url=run_url(base_url, str(run.id)),
    )


__all__ = ["NoticeKind", "RunNotice", "notice_of", "run_url"]
