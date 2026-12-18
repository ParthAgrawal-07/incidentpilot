"""Events a run emits while it executes, for the EventSink port (Observer pattern).

Sinks log them, trace them, or push them to a UI. They describe what happened; they never
change what happens next.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.budget import Usage
from incidentpilot.domain.fix import Decision
from incidentpilot.domain.run import RunStatus


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    at: datetime


class RunStarted(_Event):
    kind: Literal["run_started"] = "run_started"
    resumed: bool = False


class StepStarted(_Event):
    kind: Literal["step_started"] = "step_started"
    step_id: str
    attempt: int = Field(ge=1)


class StepFinished(_Event):
    kind: Literal["step_finished"] = "step_finished"
    step_id: str
    attempts: int = Field(ge=0)
    reused: bool = Field(default=False, description="Result came from the store, not a call.")


class StepRetrying(_Event):
    kind: Literal["step_retrying"] = "step_retrying"
    step_id: str
    attempt: int = Field(ge=1, description="The attempt that just failed.")
    delay_s: float = Field(ge=0)
    error: str


class StepFailed(_Event):
    kind: Literal["step_failed"] = "step_failed"
    step_id: str
    attempts: int = Field(ge=0)
    error: str


class StepSkipped(_Event):
    kind: Literal["step_skipped"] = "step_skipped"
    step_id: str
    reason: str


class ToolCalled(_Event):
    """An agent called a tool. ``error`` is set when the call failed."""

    kind: Literal["tool_called"] = "tool_called"
    step_id: str
    tool: str
    items: int = Field(default=0, ge=0)
    truncated: bool = False
    error: str | None = None
    redacted: int = Field(default=0, ge=0)
    """Secrets and personal data the guardrails took out of the result (IP-17)."""
    withheld: int = Field(default=0, ge=0)
    """Items withheld from the model because they read as instructions (IP-17)."""


class ClaimDropped(_Event):
    """An agent's claim was not kept because its citations do not hold up (FR-5)."""

    kind: Literal["claim_dropped"] = "claim_dropped"
    step_id: str
    claim: str
    reason: str


class StepsAdded(_Event):
    """A step added steps to the run's graph while it ran (e.g. the critic's follow-ups)."""

    kind: Literal["steps_added"] = "steps_added"
    step_id: str
    added: tuple[str, ...]


class ClaimRejected(_Event):
    """The critic took a claim out of the report: its evidence does not support it."""

    kind: Literal["claim_rejected"] = "claim_rejected"
    step_id: str
    claim: str
    reason: str


class ApprovalRequested(_Event):
    """A step proposed a tested fix; the run now waits for a person to approve or reject it."""

    kind: Literal["approval_requested"] = "approval_requested"
    step_id: str


class FixDecided(_Event):
    """A person approved or rejected the run's fix, which ended the run (IP-16)."""

    kind: Literal["fix_decided"] = "fix_decided"
    step_id: str
    decision: Decision
    status: RunStatus


class RunFinished(_Event):
    kind: Literal["run_finished"] = "run_finished"
    status: RunStatus
    reason: str | None
    usage: Usage


RunEvent = Annotated[
    RunStarted
    | StepStarted
    | StepFinished
    | StepRetrying
    | StepFailed
    | StepSkipped
    | ToolCalled
    | ClaimDropped
    | StepsAdded
    | ClaimRejected
    | ApprovalRequested
    | FixDecided
    | RunFinished,
    Field(discriminator="kind"),
]
