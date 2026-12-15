"""Property-based tests (Hypothesis) for the incident lifecycle and alert model."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.domain.models import (
    Alert,
    Incident,
    IncidentStatus,
    InvalidTransitionError,
    Severity,
)
from tests.conftest import FROZEN_NOW

pytestmark = pytest.mark.property

names = st.text(min_size=1, max_size=40)
alerts = st.builds(
    Alert,
    name=names,
    service=names,
    severity=st.sampled_from(Severity),
    summary=st.text(max_size=80),
    labels=st.dictionaries(st.text(max_size=10), st.text(max_size=10), max_size=4),
    starts_at=st.just(FROZEN_NOW),
)


@given(alert=alerts, moves=st.lists(st.sampled_from(IncidentStatus), max_size=20))
def test_any_move_sequence_keeps_a_legal_history(alert: Alert, moves: list[IncidentStatus]) -> None:
    incident = Incident(alert=alert, opened_at=FROZEN_NOW)
    resolved = False
    for target in moves:
        allowed = incident.can_move_to(target)
        try:
            moved = incident.move_to(target)
        except InvalidTransitionError:
            assert not allowed
            continue
        assert allowed
        assert moved.id == incident.id
        incident = moved
        resolved = resolved or incident.status is IncidentStatus.RESOLVED
    assert resolved == (incident.status is IncidentStatus.RESOLVED)


@given(target=st.sampled_from(IncidentStatus), alert=alerts)
def test_resolved_is_absorbing(target: IncidentStatus, alert: Alert) -> None:
    resolved = Incident(alert=alert, opened_at=FROZEN_NOW, status=IncidentStatus.RESOLVED)
    assert not resolved.can_move_to(target)


@given(alert=alerts)
def test_alert_survives_a_json_round_trip(alert: Alert) -> None:
    assert Alert.model_validate_json(alert.model_dump_json()) == alert
