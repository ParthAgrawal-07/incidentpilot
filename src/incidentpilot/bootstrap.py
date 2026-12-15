"""Composition root: the only module that picks concrete adapters for ports."""

from dataclasses import dataclass

from incidentpilot.adapters.clock import SystemClock
from incidentpilot.adapters.memory import InMemoryIncidentRepository
from incidentpilot.config import Settings
from incidentpilot.domain.services import IncidentService


@dataclass(frozen=True)
class Container:
    """Everything the entry points need, already wired."""

    settings: Settings
    incidents: IncidentService


def build_container(settings: Settings | None = None) -> Container:
    """Wire adapters to ports. Swap adapters here, nowhere else."""
    resolved = settings or Settings()
    incidents = IncidentService(repository=InMemoryIncidentRepository(), clock=SystemClock())
    return Container(settings=resolved, incidents=incidents)
