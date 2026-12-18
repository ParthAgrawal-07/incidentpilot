"""A run as rows: its header, one row per step, and each step's evidence and findings (IP-36).

``to_rows`` and ``from_rows`` are pure and inverse, so the store can write only the rows whose
content changed since its last save (ADR-0030). Each row carries a digest of its content.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from incidentpilot.domain.findings import Evidence, Finding
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import Run, StepState

ITEMS = ("findings", "evidence")
"""StepState fields stored as rows of their own."""


def digest(payload: Any) -> str:
    """A stable hash of a JSON payload (keys sorted)."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class StepRows:
    """One step: where it sits in the graph, its definition, its state, and its items."""

    step_id: str
    position: int
    definition: dict[str, Any]
    state: dict[str, Any]
    findings: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]

    @property
    def digest(self) -> str:
        """Changes when anything about the step does, so the step's rows are rewritten."""
        return digest([self.position, self.definition, self.state, self.findings, self.evidence])


@dataclass(frozen=True)
class RunRows:
    header: dict[str, Any]
    """The run without its graph and step states."""
    steps: tuple[StepRows, ...]

    @property
    def header_digest(self) -> str:
        return digest(self.header)


def to_rows(run: Run) -> RunRows:
    """The run split into rows, steps in graph order."""
    header = run.model_dump(mode="json", exclude={"graph", "steps"})
    steps = tuple(
        StepRows(
            step_id=step.id,
            position=position,
            definition=step.model_dump(mode="json"),
            state=run.steps[step.id].model_dump(mode="json", exclude=set(ITEMS)),
            findings=tuple(f.model_dump(mode="json") for f in run.steps[step.id].findings),
            evidence=tuple(e.model_dump(mode="json") for e in run.steps[step.id].evidence),
        )
        for position, step in enumerate(run.graph.steps)
    )
    return RunRows(header=header, steps=steps)


def from_rows(header: dict[str, Any], steps: Iterable[StepRows]) -> Run:
    """The run the rows describe. Raises pydantic's ValidationError for rows that do not fit."""
    ordered = sorted(steps, key=lambda s: s.position)
    graph = TaskGraph(steps=tuple(Step.model_validate(s.definition) for s in ordered))
    states = {
        s.step_id: StepState.model_validate(
            {
                **s.state,
                "findings": tuple(Finding.model_validate(f) for f in s.findings),
                "evidence": tuple(Evidence.model_validate(e) for e in s.evidence),
            }
        )
        for s in ordered
    }
    return Run.model_validate({**header, "graph": graph, "steps": states})
