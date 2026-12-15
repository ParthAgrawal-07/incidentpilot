"""Keep the UML state machine in docs/architecture honest."""

import re
from datetime import UTC, datetime
from itertools import product
from pathlib import Path

from incidentpilot.domain.models import Alert, Incident, IncidentStatus, Severity

DIAGRAM = Path(__file__).parents[2] / "docs" / "architecture" / "incident-lifecycle.md"
EDGE = re.compile(r"^\s*([A-Z_]+)\s*-->\s*([A-Z_]+)\b", re.MULTILINE)


def _documented_transitions() -> set[tuple[IncidentStatus, IncidentStatus]]:
    text = DIAGRAM.read_text(encoding="utf-8")
    return {(IncidentStatus[src], IncidentStatus[dst]) for src, dst in EDGE.findall(text)}


def _incident_in(status: IncidentStatus) -> Incident:
    alert = Alert(name="A", service="s", severity=Severity.INFO, starts_at=datetime.now(UTC))
    return Incident(alert=alert, opened_at=datetime.now(UTC), status=status)


def test_state_diagram_matches_domain_rules() -> None:
    allowed = {
        (src, dst)
        for src, dst in product(IncidentStatus, IncidentStatus)
        if _incident_in(src).can_move_to(dst)
    }
    assert _documented_transitions() == allowed
