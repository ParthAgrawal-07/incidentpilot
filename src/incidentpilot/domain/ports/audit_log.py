"""Audit log port (ADR-0048): append-only, newest first when read."""

from typing import Protocol

from incidentpilot.domain.audit import AuditEvent
from incidentpilot.domain.paging import Mark


class AuditLog(Protocol):
    async def record(self, event: AuditEvent) -> None: ...

    async def recent(
        self,
        limit: int,
        *,
        actor: str | None = None,
        action: str | None = None,
        before: Mark | None = None,
    ) -> list[AuditEvent]:
        """Newest first, at most ``limit``, all older than ``before``, optionally only one
        actor's or one action's."""
        ...
