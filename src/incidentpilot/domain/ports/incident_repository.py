"""Persistence port for incidents."""

from typing import Protocol
from uuid import UUID

from incidentpilot.domain.models import Incident


class IncidentRepository(Protocol):
    """Stores and loads incidents. Postgres in production, in-memory in tests."""

    def save(self, incident: Incident) -> None:
        """Insert or replace an incident."""
        ...

    def get(self, incident_id: UUID) -> Incident | None:
        """Return the incident, or None when it does not exist."""
        ...
