"""Keep the UML state machines in docs/architecture honest."""

import re
from datetime import UTC, datetime
from enum import StrEnum
from itertools import product
from pathlib import Path

import pytest

from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.models import Alert, Incident, IncidentStatus, Severity
from incidentpilot.domain.run import Run, RunStatus

DOCS = Path(__file__).parents[2] / "docs" / "architecture"
EDGE = re.compile(r"^\s*([A-Z_]+)\s*-->\s*([A-Z_]+)\b", re.MULTILINE)
NOW = datetime(2026, 12, 21, tzinfo=UTC)


def _documented[S: StrEnum](diagram: str, states: type[S]) -> set[tuple[S, S]]:
    text = (DOCS / diagram).read_text(encoding="utf-8")
    return {(states[src], states[dst]) for src, dst in EDGE.findall(text)}


def _incident_in(status: IncidentStatus) -> Incident:
    alert = Alert(name="A", service="s", severity=Severity.INFO, starts_at=NOW)
    return Incident(alert=alert, opened_at=NOW, status=status)


def _run_in(status: RunStatus) -> Run:
    run = Run.create(TaskGraph.of(Step(id="a", action="x")), created_at=NOW)
    return run.model_copy(update={"status": status})


def test_incident_diagram_matches_domain_rules() -> None:
    allowed = {
        (src, dst)
        for src, dst in product(IncidentStatus, IncidentStatus)
        if _incident_in(src).can_move_to(dst)
    }
    assert _documented("incident-lifecycle.md", IncidentStatus) == allowed


def test_run_diagram_matches_domain_rules() -> None:
    allowed = {
        (src, dst) for src, dst in product(RunStatus, RunStatus) if _run_in(src).can_move_to(dst)
    }
    assert _documented("run-lifecycle.md", RunStatus) == allowed


@pytest.mark.parametrize("diagram", ["incident-lifecycle.md", "run-lifecycle.md"])
def test_diagram_has_transitions(diagram: str) -> None:
    assert EDGE.findall((DOCS / diagram).read_text(encoding="utf-8"))
