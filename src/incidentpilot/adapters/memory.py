"""In-memory adapters used by unit tests and local runs."""

from uuid import UUID

from incidentpilot.domain.events import RunEvent
from incidentpilot.domain.models import Incident
from incidentpilot.domain.run import Run, StepResult


class InMemoryIncidentRepository:
    """Dictionary-backed IncidentRepository. Not thread-safe; tests only."""

    def __init__(self) -> None:
        self._items: dict[UUID, Incident] = {}

    def save(self, incident: Incident) -> None:
        self._items[incident.id] = incident

    def get(self, incident_id: UUID) -> Incident | None:
        return self._items.get(incident_id)


class InMemoryStateStore:
    """Dictionary-backed StateStore. Keeps the last version of each run; tests and local runs."""

    def __init__(self) -> None:
        self.runs: dict[UUID, Run] = {}
        self.results: dict[str, StepResult] = {}
        self.saves = 0

    async def save_run(self, run: Run) -> None:
        self.runs[run.id] = run
        self.saves += 1

    async def load_run(self, run_id: UUID) -> Run | None:
        return self.runs.get(run_id)

    async def get_step_result(self, key: str) -> StepResult | None:
        return self.results.get(key)

    async def put_step_result(self, key: str, result: StepResult) -> None:
        self.results.setdefault(key, result)


class InMemoryEventSink:
    """Collects events in a list, in the order they were published."""

    def __init__(self) -> None:
        self.events: list[RunEvent] = []

    async def publish(self, event: RunEvent) -> None:
        self.events.append(event)

    def kinds(self) -> list[str]:
        return [event.kind for event in self.events]
