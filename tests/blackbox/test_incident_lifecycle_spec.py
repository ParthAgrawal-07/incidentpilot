"""Black-box: the incident lifecycle, tested from requirement FR-7 alone.

The expected table below is copied from the requirement text, not from the code:
"OPEN, INVESTIGATING, DIAGNOSED, RESOLVED (DIAGNOSED may return to INVESTIGATING);
illegal moves are refused." Any status may also be RESOLVED when the alert clears.
Technique: state-transition table (every pair of states is one test case).
"""

from itertools import product

import pytest

from incidentpilot.domain.models import (
    Alert,
    Incident,
    IncidentStatus,
    InvalidTransitionError,
)
from tests.conftest import FROZEN_NOW

OPEN, INV, DIAG, RES = (
    IncidentStatus.OPEN,
    IncidentStatus.INVESTIGATING,
    IncidentStatus.DIAGNOSED,
    IncidentStatus.RESOLVED,
)
SPEC_ALLOWED = {(OPEN, INV), (OPEN, RES), (INV, DIAG), (INV, RES), (DIAG, INV), (DIAG, RES)}
ALL_PAIRS = list(product(IncidentStatus, IncidentStatus))


def _incident(alert: Alert, status: IncidentStatus) -> Incident:
    return Incident(alert=alert, opened_at=FROZEN_NOW, status=status)


@pytest.mark.parametrize(("source", "target"), sorted(SPEC_ALLOWED))
def test_allowed_move_changes_status_only(
    alert: Alert, source: IncidentStatus, target: IncidentStatus
) -> None:
    before = _incident(alert, source)
    after = before.move_to(target)
    assert after.status is target
    assert (after.id, after.alert, after.opened_at) == (before.id, before.alert, before.opened_at)
    assert before.status is source, "the original incident is never mutated"


@pytest.mark.parametrize(
    ("source", "target"), [pair for pair in ALL_PAIRS if pair not in SPEC_ALLOWED]
)
def test_illegal_move_is_refused_with_a_clear_message(
    alert: Alert, source: IncidentStatus, target: IncidentStatus
) -> None:
    incident = _incident(alert, source)
    with pytest.raises(InvalidTransitionError) as raised:
        incident.move_to(target)
    message = str(raised.value)
    assert str(source) in message
    assert str(target) in message
    assert str(incident.id) in message


def test_new_incident_starts_open(alert: Alert) -> None:
    assert Incident(alert=alert, opened_at=FROZEN_NOW).status is OPEN
