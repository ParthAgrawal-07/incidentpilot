"""Shared fixtures. Unit tests use fakes and in-memory adapters only: no network, no LLM."""

from datetime import UTC, datetime

import pytest

from incidentpilot.adapters.clock import FixedClock
from incidentpilot.adapters.memory import InMemoryIncidentRepository
from incidentpilot.domain.models import Alert, Severity

FROZEN_NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(FROZEN_NOW)


@pytest.fixture
def repository() -> InMemoryIncidentRepository:
    return InMemoryIncidentRepository()


@pytest.fixture
def alert() -> Alert:
    return Alert(
        name="HighErrorRate",
        service="orders",
        severity=Severity.CRITICAL,
        summary="5xx rate above 5% for 2 minutes",
        labels={"team": "demo"},
        starts_at=FROZEN_NOW,
    )
