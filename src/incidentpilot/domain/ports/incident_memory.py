"""Port: remembers resolved incidents and finds the ones most like a new alert (IP-18)."""

from __future__ import annotations

from typing import Protocol

from incidentpilot.domain.memory import PastIncident
from incidentpilot.domain.models import Alert


class IncidentMemory(Protocol):
    async def remember(self, incident: PastIncident) -> None:
        """Store an incident (the same id replaces the earlier version)."""
        ...

    async def similar(self, alert: Alert, limit: int) -> list[PastIncident]:
        """The most similar past incidents, best first, with their scores."""
        ...
