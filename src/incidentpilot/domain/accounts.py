"""People who signed up, and the runs they started (ADR-0038)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class Account(BaseModel):
    """Who a session belongs to. The password lives with the identity provider, never here."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    email: str
    two_factor: bool = False
    """Signing in takes a code from an authenticator app as well (ADR-0061)."""


class StartedRun(BaseModel):
    """One line of a person's history."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    preset: str
    started_at: datetime
