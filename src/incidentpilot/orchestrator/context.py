"""What a step handler receives and must return."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from pydantic import JsonValue

from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.graph import Step
from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator.budget_tracker import BudgetTracker


class NonRetryableStepError(Exception):
    """Raise from a handler when another attempt cannot help (bad input, missing config)."""


class UnknownActionError(LookupError):
    """A step names an action that has no handler; raised before the run starts."""

    def __init__(self, actions: set[str]) -> None:
        super().__init__("no handler for action(s): " + ", ".join(sorted(actions)))
        self.actions = actions


@dataclass(frozen=True)
class StepContext:
    """Everything a handler may use. Handlers charge LLM tokens and cost to ``budget``."""

    run_id: UUID
    incident_id: UUID | None
    step: Step
    attempt: int
    idempotency_key: str
    upstream: Mapping[str, Mapping[str, JsonValue]]
    """Outputs of the steps this one depends on, by step id."""
    budget: BudgetTracker
    upstream_steps: Mapping[str, Step] = field(default_factory=dict)
    """The steps this one depends on, by id (what they were asked to do)."""
    upstream_findings: Mapping[str, tuple[Finding, ...]] = field(default_factory=dict)
    """Findings of the steps this one depends on that succeeded, by step id."""
    upstream_evidence: Mapping[str, Evidence] = field(default_factory=dict)
    """The evidence store of the steps this one depends on: cited observations by id."""


class StepHandler(Protocol):
    """An agent or tool call that performs one step. Must be safe to call again on retry."""

    async def __call__(self, ctx: StepContext) -> StepResult: ...
