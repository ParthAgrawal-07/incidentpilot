"""The audit log: who did what to which run, and whether it was allowed (ADR-0048).

Every request that starts a run, decides a fix or reads the audit log is recorded, and so is
every refused one. An event names the actor and the target, never a key or a request body.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

ANONYMOUS = "anonymous"
"""The actor when no access list is configured and no key was sent."""
ALERTMANAGER = "alertmanager"
"""The actor for runs started by the alert webhook."""


class Outcome(StrEnum):
    ALLOWED = "allowed"
    DENIED = "denied"
    FAILED = "failed"


class AuditEvent(BaseModel):
    """One thing someone did, or tried to do."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    at: datetime
    actor: str = Field(max_length=100)
    role: str | None = None
    team: str | None = None
    action: str = Field(max_length=50)
    target: str | None = Field(default=None, max_length=200)
    outcome: Outcome
    detail: str | None = Field(default=None, max_length=500)


__all__ = ["ALERTMANAGER", "ANONYMOUS", "AuditEvent", "Outcome"]
