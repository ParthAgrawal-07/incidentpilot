"""Port: tells the team that a run finished (ADR-0047)."""

from __future__ import annotations

from typing import Protocol

from incidentpilot.domain.notify import RunNotice


class Notifier(Protocol):
    async def notify(self, notice: RunNotice) -> None:
        """Deliver the notice. Raises on failure; the caller decides what a failure means."""
        ...
