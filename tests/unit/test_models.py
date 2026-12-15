from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from incidentpilot.domain.models import (
    Alert,
    Incident,
    IncidentStatus,
    InvalidTransitionError,
    Severity,
)

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def test_alert_is_immutable(alert: Alert) -> None:
    with pytest.raises(ValidationError):
        alert.service = "payments"  # type: ignore[misc]


def test_alert_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        Alert.model_validate(
            {
                "name": "X",
                "service": "s",
                "severity": "info",
                "starts_at": NOW,
                "surprise": 1,
            }
        )


def test_alert_requires_a_service_name() -> None:
    with pytest.raises(ValidationError):
        Alert(name="X", service="", severity=Severity.INFO, starts_at=NOW)


def test_new_incident_starts_open(alert: Alert) -> None:
    assert Incident(alert=alert, opened_at=NOW).status is IncidentStatus.OPEN


@pytest.mark.parametrize(
    ("path", "final"),
    [
        ([IncidentStatus.INVESTIGATING, IncidentStatus.DIAGNOSED], IncidentStatus.DIAGNOSED),
        ([IncidentStatus.INVESTIGATING, IncidentStatus.RESOLVED], IncidentStatus.RESOLVED),
        ([IncidentStatus.RESOLVED], IncidentStatus.RESOLVED),
        (
            [
                IncidentStatus.INVESTIGATING,
                IncidentStatus.DIAGNOSED,
                IncidentStatus.INVESTIGATING,
            ],
            IncidentStatus.INVESTIGATING,
        ),
    ],
)
def test_allowed_transitions(
    alert: Alert, path: list[IncidentStatus], final: IncidentStatus
) -> None:
    incident = Incident(alert=alert, opened_at=NOW)
    for status in path:
        incident = incident.move_to(status)
    assert incident.status is final


@pytest.mark.parametrize(
    ("start_path", "target"),
    [
        ([], IncidentStatus.DIAGNOSED),
        ([IncidentStatus.RESOLVED], IncidentStatus.OPEN),
        ([IncidentStatus.RESOLVED], IncidentStatus.INVESTIGATING),
    ],
)
def test_forbidden_transitions_raise(
    alert: Alert, start_path: list[IncidentStatus], target: IncidentStatus
) -> None:
    incident = Incident(alert=alert, opened_at=NOW)
    for status in start_path:
        incident = incident.move_to(status)
    assert not incident.can_move_to(target)
    with pytest.raises(InvalidTransitionError):
        incident.move_to(target)


def test_move_to_returns_a_copy(alert: Alert) -> None:
    incident = Incident(alert=alert, opened_at=NOW)
    moved = incident.move_to(IncidentStatus.INVESTIGATING)
    assert incident.status is IncidentStatus.OPEN
    assert moved.id == incident.id
