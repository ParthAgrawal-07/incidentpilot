"""Port: a run's events kept in order, so a reader in another process can follow them (IP-22)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from incidentpilot.domain.events import RunEvent


@dataclass(frozen=True)
class LoggedEvent:
    """One event and its position in its run's log. ``id`` is opaque: pass it back as-is."""

    id: str
    event: RunEvent


class RunEventLog(Protocol):
    """Keeps each run's recent events for readers such as the API's event stream.

    It is also an EventSink (``publish``), so the scheduler and agents write to it like any
    other sink. Old runs and very long runs are trimmed; a reader sees what is still kept.
    """

    async def publish(self, event: RunEvent) -> None:
        """Append the event to its run's log."""
        ...

    async def read(
        self, run_id: UUID, after: str | None = None, *, wait_s: float = 0.0
    ) -> list[LoggedEvent]:
        """The run's events after ``after`` (all kept events when None), oldest first.

        When there are none yet, wait up to ``wait_s`` seconds for the next one, then return
        what arrived (possibly nothing).
        """
        ...
