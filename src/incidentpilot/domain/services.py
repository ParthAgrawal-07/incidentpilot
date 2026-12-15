"""Domain services: use cases that combine models and ports."""

from incidentpilot.domain.models import Alert, Incident
from incidentpilot.domain.ports import Clock, IncidentRepository


class IncidentService:
    """Opens incidents for incoming alerts."""

    def __init__(self, repository: IncidentRepository, clock: Clock) -> None:
        self._repository = repository
        self._clock = clock

    def open_incident(self, alert: Alert) -> Incident:
        """Create, store and return a new OPEN incident for the alert."""
        incident = Incident(alert=alert, opened_at=self._clock.now())
        self._repository.save(incident)
        return incident
