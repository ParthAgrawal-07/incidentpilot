"""In-memory adapters used by unit tests and local runs."""

from uuid import UUID

from incidentpilot.domain.models import Incident


class InMemoryIncidentRepository:
    """Dictionary-backed IncidentRepository. Not thread-safe; tests only."""

    def __init__(self) -> None:
        self._items: dict[UUID, Incident] = {}

    def save(self, incident: Incident) -> None:
        self._items[incident.id] = incident

    def get(self, incident_id: UUID) -> Incident | None:
        return self._items.get(incident_id)
