"""The audit log: who did what to which run, and whether it was allowed (ADR-0048).

Every request that starts a run, decides a fix or reads the audit log is recorded, and so is
every refused one. An event names the actor and the target, never a key or a request body.

Each stored event has a number and a seal: a hash of the event, its number and the seal before it
(ADR-0067). Someone who changes, removes or slips in an event breaks every seal after it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

ANONYMOUS = "anonymous"
"""The actor when no access list is configured and no key was sent."""
ALERTMANAGER = "alertmanager"
"""The actor for runs started by the alert webhook."""


class Outcome(StrEnum):
    ALLOWED = "allowed"
    DENIED = "denied"
    FAILED = "failed"


class AuditEvent(BaseModel):
    """One thing someone did, or tried to do."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    at: datetime
    actor: str = Field(max_length=100)
    role: str | None = None
    team: str | None = None
    action: str = Field(max_length=50)
    target: str | None = Field(default=None, max_length=200)
    outcome: Outcome
    detail: str | None = Field(default=None, max_length=500)


@dataclass(frozen=True)
class Seal:
    """Where an event stands in the log, and the hash that ties it to the one before."""

    number: int
    value: str


FIRST = Seal(0, "")
"""What the first sealed event follows."""


@dataclass(frozen=True)
class AuditCheck:
    """What reading the whole log found."""

    last: Seal = FIRST
    """The last event that is as it was written. Older copies of the log must hold it too."""
    broken_at: int | None = None
    """The number of the first event that is not, or that is missing; None when all are."""


def seal_after(before: Seal, event: AuditEvent) -> Seal:
    number = before.number + 1
    held = event.model_dump(mode="json") | {"at": event.at.astimezone(UTC).isoformat()}
    body = json.dumps([number, before.value, held], sort_keys=True, separators=(",", ":"))
    return Seal(number, hashlib.sha256(body.encode()).hexdigest())


def check_seals(
    events: Iterable[tuple[Seal, AuditEvent]], after: AuditCheck | None = None
) -> AuditCheck:
    """Follow the seals, oldest first. ``after`` is what the check of the events before found."""
    found = after or AuditCheck()
    for held, event in events:
        if found.broken_at is not None:
            break
        right = seal_after(found.last, event)
        found = AuditCheck(right) if held == right else AuditCheck(found.last, right.number)
    return found


__all__ = [
    "ALERTMANAGER",
    "ANONYMOUS",
    "FIRST",
    "AuditCheck",
    "AuditEvent",
    "Outcome",
    "Seal",
    "check_seals",
    "seal_after",
]
