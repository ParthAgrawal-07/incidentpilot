"""Ports: interfaces the domain needs from the outside world.

Adapters implement these protocols; only bootstrap.py chooses which adapter to use.
"""

from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.incident_repository import IncidentRepository

__all__ = ["Clock", "IncidentRepository"]
