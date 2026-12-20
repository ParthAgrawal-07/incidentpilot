"""The report in plain words, for someone who is not an expert (ADR-0045).

The full report (ranked findings, signals, timeline, rejected claims) is for the engineer who
digs in. Most readers want three answers first: what happened, what to do now, and how sure
IncidentPilot is. ``explain`` writes them from the report's own fields, with fixed wording per
kind of fault, so nothing here comes from a model and nothing here can say more than the
evidence did. What to do is always a safe first step; a step that changes something in
production is only suggested when the cause is of high or medium certainty.

Everything here is pure.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from incidentpilot.domain.confidence import Certainty
from incidentpilot.domain.findings import RootCauseCategory

WHAT: dict[RootCauseCategory, str] = {
    RootCauseCategory.CODE_CHANGE: "{s} started failing after a recent change to its code.",
    RootCauseCategory.CONFIG: "{s} is failing because one of its settings has a wrong value.",
    RootCauseCategory.APPLICATION: "{s} itself is failing: its own errors or slowness rose, "
    "with no database, network or setting problem in view.",
    RootCauseCategory.RESOURCE: "{s} is running out of memory, so it slows down or restarts.",
    RootCauseCategory.DATABASE: "{s}'s database queries became slow, and everything waiting "
    "on {s} slowed down too.",
    RootCauseCategory.NETWORK: "{s}'s calls to another service are timing out, although that "
    "service itself looks healthy.",
    RootCauseCategory.AVAILABILITY: "{s} is down: it stopped answering.",
}

DO: dict[RootCauseCategory, str] = {
    RootCauseCategory.CODE_CHANGE: "Look at the recent change to {s} and roll it back if it "
    "matches.",
    RootCauseCategory.CONFIG: "Compare {s}'s settings with its last working version and "
    "restore the value that changed.",
    RootCauseCategory.APPLICATION: "Read {s}'s error logs around the start of the alert, and "
    "roll back {s}'s last deploy if the errors started with it.",
    RootCauseCategory.RESOURCE: "Restart {s} to get it working again for now, then look for "
    "what keeps using memory.",
    RootCauseCategory.DATABASE: "Check {s}'s database for slow or blocked queries and for "
    "load on the database server.",
    RootCauseCategory.NETWORK: "Check the connection from {s} to the service it calls: "
    "timeouts, DNS and network rules.",
    RootCauseCategory.AVAILABILITY: "Start {s} again and check why it stopped (crash, "
    "deploy or host).",
}

SURE: dict[Certainty, str] = {
    Certainty.HIGH: "Confident: the metrics and the investigation agree.",
    Certainty.MEDIUM: "Fairly sure: check the evidence before acting.",
    Certainty.LOW: "Unsure: treat this as a lead, not an answer.",
    Certainty.INSUFFICIENT: "Not enough evidence to name a cause.",
}

CAREFUL = (
    "Before changing anything in production, check the evidence listed below: this is only a lead."
)


class PlainSummary(BaseModel):
    """What happened, what to do, how sure, and whether it happened before."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    what_happened: str
    what_to_do: str
    how_sure: str
    seen_before: str | None = None


def explain(
    service: str | None,
    category: RootCauseCategory | None,
    certainty: Certainty | None,
    *,
    fix_proposed: bool = False,
    insufficient: Sequence[str] = (),
    seen_before: str | None = None,
) -> PlainSummary:
    """The plain summary of a report's conclusion."""
    level = certainty or Certainty.MEDIUM
    name = service or "a service"
    if service is None or category is None or level is Certainty.INSUFFICIENT:
        reasons = "; ".join(insufficient) if insufficient else "the evidence does not point at one"
        return PlainSummary(
            what_happened=f"IncidentPilot could not tell what caused this alert: {reasons}.",
            what_to_do="Look at the services listed below yourself, starting with any whose "
            "metrics or logs are missing.",
            how_sure=SURE[Certainty.INSUFFICIENT],
            seen_before=seen_before,
        )
    what = WHAT[category].format(s=name)
    if level in (Certainty.HIGH, Certainty.MEDIUM):
        do = DO[category].format(s=name)
        if fix_proposed:
            do += " A proposed fix has been tested and is waiting for approval."
    else:
        do = CAREFUL
    return PlainSummary(
        what_happened=what[0].upper() + what[1:],
        what_to_do=do,
        how_sure=SURE[level],
        seen_before=seen_before,
    )


__all__ = ["PlainSummary", "explain"]
