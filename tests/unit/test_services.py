from incidentpilot.adapters.clock import FixedClock
from incidentpilot.adapters.memory import InMemoryIncidentRepository
from incidentpilot.domain.models import Alert, IncidentStatus
from incidentpilot.domain.services import IncidentService
from tests.conftest import FROZEN_NOW


def test_open_incident_stores_an_open_incident(
    alert: Alert, repository: InMemoryIncidentRepository, clock: FixedClock
) -> None:
    service = IncidentService(repository=repository, clock=clock)

    incident = service.open_incident(alert)

    assert incident.status is IncidentStatus.OPEN
    assert incident.opened_at == FROZEN_NOW
    assert repository.get(incident.id) == incident


def test_repository_returns_none_for_unknown_id(repository: InMemoryIncidentRepository) -> None:
    from uuid import uuid4

    assert repository.get(uuid4()) is None


def test_system_clock_is_timezone_aware() -> None:
    from incidentpilot.adapters.clock import SystemClock

    assert SystemClock().now().tzinfo is not None
