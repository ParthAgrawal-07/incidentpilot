"""Observer port: where run events go."""

from typing import Protocol

from incidentpilot.domain.events import RunEvent


class EventSink(Protocol):
    """Receives every event of every run. Must not raise; a failing sink is logged and skipped."""

    async def publish(self, event: RunEvent) -> None:
        """Handle one event."""
        ...
