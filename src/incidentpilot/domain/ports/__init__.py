"""Ports: interfaces the domain needs from the outside world.

Adapters implement these protocols; only bootstrap.py chooses which adapter to use.
"""

from incidentpilot.domain.ports.cache import Cache
from incidentpilot.domain.ports.change_request import ChangeRequestPort
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.codebase import CodebasePort
from incidentpilot.domain.ports.event_log import LoggedEvent, RunEventLog
from incidentpilot.domain.ports.event_sink import EventSink
from incidentpilot.domain.ports.idempotency import IdempotencyStore
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.incident_repository import IncidentRepository
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.sandbox import SandboxPort
from incidentpilot.domain.ports.state_store import StateStore
from incidentpilot.domain.ports.tool_port import ToolPort

__all__ = [
    "Cache",
    "ChangeRequestPort",
    "Claim",
    "Clock",
    "CodebasePort",
    "EventSink",
    "IdempotencyStore",
    "IncidentMemory",
    "IncidentRepository",
    "LLMClient",
    "LoggedEvent",
    "RunEventLog",
    "RunQueue",
    "SandboxPort",
    "StateStore",
    "ToolPort",
]
