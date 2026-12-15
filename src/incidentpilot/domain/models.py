"""Core domain types shared by every layer.

Every value that crosses a boundary is an immutable Pydantic model, so agents and
adapters exchange validated data rather than free text.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class Severity(StrEnum):
    """How urgent an alert is, mirroring Alertmanager's severity label."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class IncidentStatus(StrEnum):
    """Lifecycle of an incident from alert to human decision."""

    OPEN = "open"
    INVESTIGATING = "investigating"
    DIAGNOSED = "diagnosed"
    RESOLVED = "resolved"


_ALLOWED_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]] = {
    IncidentStatus.OPEN: frozenset({IncidentStatus.INVESTIGATING, IncidentStatus.RESOLVED}),
    IncidentStatus.INVESTIGATING: frozenset({IncidentStatus.DIAGNOSED, IncidentStatus.RESOLVED}),
    IncidentStatus.DIAGNOSED: frozenset({IncidentStatus.INVESTIGATING, IncidentStatus.RESOLVED}),
    IncidentStatus.RESOLVED: frozenset(),
}


class InvalidTransitionError(ValueError):
    """Raised when an incident is moved to a status its current status cannot reach."""


class Alert(BaseModel):
    """A firing alert as received from Alertmanager (or any other source)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, description="Alert rule name, e.g. HighErrorRate.")
    service: str = Field(min_length=1, description="Service the alert fired for.")
    severity: Severity
    summary: str = ""
    labels: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime


class Incident(BaseModel):
    """An investigation opened for one alert."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    alert: Alert
    status: IncidentStatus = IncidentStatus.OPEN
    opened_at: datetime

    def can_move_to(self, target: IncidentStatus) -> bool:
        """Return True when the lifecycle allows moving from the current status to target."""
        return target in _ALLOWED_TRANSITIONS[self.status]

    def move_to(self, target: IncidentStatus) -> Incident:
        """Return a copy in the target status, or raise InvalidTransitionError."""
        if not self.can_move_to(target):
            msg = f"cannot move incident {self.id} from {self.status} to {target}"
            raise InvalidTransitionError(msg)
        return self.model_copy(update={"status": target})
