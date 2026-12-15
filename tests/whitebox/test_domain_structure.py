"""White-box: tests chosen from the code's structure, not its specification.

Targets every branch of `Incident.move_to` and `Incident.can_move_to`, and every row of the
private transition table, so branch coverage of `domain/models.py` stays at 100% and
`make test-mutation` has a test to kill each mutant.
"""

import pytest

from incidentpilot.domain import models
from incidentpilot.domain.models import Alert, Incident, IncidentStatus, InvalidTransitionError
from tests.conftest import FROZEN_NOW


def test_transition_table_has_a_row_for_every_status() -> None:
    assert set(models._ALLOWED_TRANSITIONS) == set(IncidentStatus)


def test_resolved_row_is_empty_so_resolved_is_terminal() -> None:
    assert models._ALLOWED_TRANSITIONS[IncidentStatus.RESOLVED] == frozenset()


@pytest.mark.parametrize("status", list(IncidentStatus))
def test_can_move_to_reads_exactly_its_own_row(alert: Alert, status: IncidentStatus) -> None:
    incident = Incident(alert=alert, opened_at=FROZEN_NOW, status=status)
    reachable = {t for t in IncidentStatus if incident.can_move_to(t)}
    assert reachable == set(models._ALLOWED_TRANSITIONS[status])


def test_move_to_true_branch_returns_new_object(alert: Alert) -> None:
    incident = Incident(alert=alert, opened_at=FROZEN_NOW)
    moved = incident.move_to(IncidentStatus.INVESTIGATING)
    assert moved is not incident
    assert moved.status is IncidentStatus.INVESTIGATING


def test_move_to_false_branch_raises_with_full_message(alert: Alert) -> None:
    incident = Incident(alert=alert, opened_at=FROZEN_NOW, status=IncidentStatus.RESOLVED)
    with pytest.raises(InvalidTransitionError) as raised:
        incident.move_to(IncidentStatus.OPEN)
    assert str(raised.value) == f"cannot move incident {incident.id} from resolved to open"
    assert isinstance(raised.value, ValueError)
