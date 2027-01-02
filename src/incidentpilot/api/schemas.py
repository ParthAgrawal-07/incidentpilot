"""Request and response bodies of the HTTP API (version 1)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.findings import Finding
from incidentpilot.domain.fix import FIX_ACTION, Approval, FixProposal, SandboxResult
from incidentpilot.domain.models import Alert
from incidentpilot.domain.review import EvidenceQuality, RootCauseReport
from incidentpilot.domain.run import Run, RunStatus, StepStatus

GROQ_KEY = re.compile(r"gsk_[A-Za-z0-9]{20,200}")


class StartRun(BaseModel):
    """POST /v1/runs: investigate this alert, optionally within a tighter budget."""

    model_config = ConfigDict(extra="forbid")

    alert: Alert
    budget: Budget | None = Field(default=None, description="Defaults to the server's budget.")


class StartDemo(BaseModel):
    """POST /v1/demo/runs: which of the fixed failures to show."""

    model_config = ConfigDict(extra="forbid")

    preset: str = Field(min_length=1, max_length=50)
    groq_api_key: SecretStr | None = Field(
        default=None,
        description="Run the demo on this Groq key instead of the server's. Kept encrypted, for"
        " this run only, and deleted when the demo ends.",
    )

    @field_validator("groq_api_key")
    @classmethod
    def _looks_like_a_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not GROQ_KEY.fullmatch(value.get_secret_value()):
            msg = "this does not look like a Groq API key"
            raise ValueError(msg)
        return value


class DecideFix(BaseModel):
    """POST /v1/runs/{id}/approve or /reject: who decides, and why."""

    model_config = ConfigDict(extra="forbid")

    approver: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Who made the decision. Needed with the shared approval token; with an"
        " access key the key's name is used instead (ADR-0048).",
    )
    comment: str | None = Field(default=None, max_length=2000)


class FixView(BaseModel):
    """The fix a run proposed, how its tests went in the sandbox, and the decision on it."""

    step_id: str
    status: str = Field(description="tested, tests_failed, no_patch or not_applicable")
    summary: str | None = None
    proposal: FixProposal | None = None
    sandbox: SandboxResult | None = None
    approval: Approval | None = None

    @classmethod
    def of(cls, run: Run) -> FixView | None:
        """The run's last fix step that finished, or None when it has none."""
        for step_id in reversed(list(run.steps)):
            state = run.steps[step_id]
            if (
                run.graph.step(step_id).action != FIX_ACTION
                or state.status is not StepStatus.SUCCEEDED
            ):
                continue
            out = state.output
            proposal = out.get("proposal")
            sandbox = out.get("sandbox")
            summary = out.get("summary")
            status = out.get("status")
            approval = run.approval if run.approval and run.approval.step_id == step_id else None
            return cls(
                step_id=step_id,
                status=status if isinstance(status, str) else "unknown",
                summary=summary if isinstance(summary, str) else None,
                proposal=FixProposal.model_validate(proposal) if proposal else None,
                sandbox=SandboxResult.model_validate(sandbox) if sandbox else None,
                approval=approval,
            )
        return None


class StepView(BaseModel):
    id: str
    action: str
    service: str | None = Field(default=None, description="The service the step looks at.")
    depends_on: list[str] = Field(default_factory=list, description="Steps it waits for.")
    status: StepStatus
    attempts: int
    error: str | None = None


def prompts_of(run: Run) -> list[str]:
    """Every prompt version the run used so far, in step order, each once."""
    used = [*run.prompts, *(state.output.get("prompt") for state in run.steps.values())]
    return list(dict.fromkeys(p for p in used if isinstance(p, str)))


class RunView(BaseModel):
    """A run as it is now."""

    id: UUID
    trace_id: str = Field(
        default="", description="OpenTelemetry trace id; open it in Jaeger to see every span."
    )
    status: RunStatus
    reason: str | None = None
    created_at: datetime
    prompts: list[str]
    usage: Usage
    budget: Budget
    steps: list[StepView]
    fix: FixView | None = Field(default=None, description="The proposed fix, if the run made one.")
    private: bool = Field(default=False, description="Only the person who started it can read it.")

    @classmethod
    def of(cls, run: Run) -> RunView:
        return cls(
            id=run.id,
            trace_id=run.trace_id,
            status=run.status,
            reason=run.reason,
            created_at=run.created_at,
            prompts=prompts_of(run),
            usage=run.usage,
            budget=run.budget,
            steps=[
                StepView(
                    id=step_id,
                    action=run.graph.step(step_id).action,
                    service=_service(run.graph.step(step_id).inputs.get("service")),
                    depends_on=sorted(run.graph.step(step_id).depends_on),
                    status=state.status,
                    attempts=state.attempts,
                    error=state.error,
                )
                for step_id, state in run.steps.items()
            ],
            fix=FixView.of(run),
            private=run.private,
        )


def _service(value: object) -> str | None:
    return value if isinstance(value, str) else None


class StepSummary(BaseModel):
    id: str
    action: str
    service: str | None = None
    status: StepStatus
    summary: str | None = None
    error: str | None = None
    dropped_claims: int = 0


class Report(BaseModel):
    """What a run found so far. ``complete`` is false until the run has ended."""

    run_id: UUID
    trace_id: str = Field(
        default="", description="OpenTelemetry trace id; open it in Jaeger to see every span."
    )
    status: RunStatus
    complete: bool
    reason: str | None = None
    alert: Alert | None = None
    root_cause: Finding | None = Field(
        default=None,
        description="The root cause: the critic's pick once reviewed, else the most confident "
        "finding.",
    )
    findings: list[Finding] = Field(
        description="Verified findings once reviewed, else every grounded finding; most "
        "confident first."
    )
    reviewed: bool = Field(
        default=False, description="True once the critic has checked every finding."
    )
    verified: RootCauseReport | None = Field(
        default=None, description="The critic's report: verified claims and rejected ones."
    )
    steps: list[StepSummary]
    usage: Usage
    prompts: list[str] = Field(description="Every prompt version the run used.")
    configuration_guidance: str | None = None
    citation_validity: EvidenceQuality | None = None
    evidence_quality: EvidenceQuality = Field(
        default_factory=EvidenceQuality,
        description="Cited evidence ids, and how many exist and back a claim the critic kept.",
    )


class SiteView(BaseModel):
    """GET /v1/site: what is switched on for everybody."""

    own_incidents: bool = Field(description="People can investigate their own incidents here.")
    free_first: bool = Field(description="A new account's first one needs no Groq key.")


class AlertmanagerAlert(BaseModel):
    """One alert in an Alertmanager webhook (payload version 4)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime = Field(alias="startsAt")
    fingerprint: str = ""


class AlertmanagerPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    version: str = "4"
    status: Literal["firing", "resolved"]
    receiver: str = ""
    group_key: str = Field(default="", alias="groupKey")
    alerts: list[AlertmanagerAlert]


class AlertOutcome(BaseModel):
    fingerprint: str
    run_id: UUID | None = None
    duplicate: bool = False
    ignored: str | None = Field(default=None, description="Why no run was started, if none was.")


class WebhookResult(BaseModel):
    alerts: list[AlertOutcome]


class Readiness(BaseModel):
    """GET /readyz: whether this API process can serve, and how many workers are alive."""

    status: Literal["ready", "not_ready"]
    checks: dict[str, str] = Field(description="Each store: ok, or the kind of error.")
    workers: list[str] | None = Field(
        default=None, description="Workers with a live heartbeat, if heartbeats are kept."
    )


class Health(BaseModel):
    status: Literal["ok"] = "ok"
