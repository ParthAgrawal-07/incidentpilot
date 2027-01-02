"""What each plan allows (ADR-0073). Who is on which plan is set by hand. Nothing takes money."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Plan(StrEnum):
    FREE = "free"
    PRO = "pro"
    TEAM = "team"


class Allowance(BaseModel):
    model_config = ConfigDict(frozen=True)

    per_month: int = Field(ge=0, description="Investigations of own incidents in a calendar month.")
    on_our_key: bool = Field(description="They may run on the server's model key.")


ALLOWANCES: Mapping[Plan, Allowance] = {
    Plan.FREE: Allowance(per_month=10, on_our_key=False),
    Plan.PRO: Allowance(per_month=100, on_our_key=True),
    Plan.TEAM: Allowance(per_month=500, on_our_key=True),
}


def month_of(now: datetime) -> datetime:
    """When the calendar month of ``now`` began, in UTC."""
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
