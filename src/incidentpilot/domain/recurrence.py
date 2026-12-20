"""Has this happened before? Comparing a diagnosis with past incidents (ADR-0045).

The planner already finds the past incidents most like a new alert (IP-18, ADR-0019) and shows
them to the model as hints. This module compares the finished diagnosis with them, so the
report can say plainly that the same fault in the same service has happened before, how often,
how the earlier one was confirmed, and what it was. A fault that keeps coming back needs a
lasting fix more than another quick recovery.

Past incidents are quoted data: only their service, category and root-cause text are used, and
they never change the ranking or the confidence. Everything here is pure.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.findings import RootCauseCategory

RECURRING_AT = 1
"""Past incidents with the same service and category needed to call the fault recurring."""
MAX_SHOWN = 3


class Precedent(BaseModel):
    """One past incident, as much of it as a comparison needs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    service: str
    category: str | None = None
    root_cause: str = Field(min_length=1, max_length=500)
    provenance: Literal["critic", "human", "resolution"] = "critic"
    score: float = 0.0


class Recurrence(BaseModel):
    """How the diagnosis compares with the past incidents the planner found."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    same: tuple[Precedent, ...] = ()
    """Same service and same kind of fault."""
    related: tuple[Precedent, ...] = ()
    """Same service with another kind of fault, or the same kind of fault elsewhere."""

    @property
    def recurring(self) -> bool:
        return len(self.same) >= RECURRING_AT

    @property
    def confirmed_by_a_person(self) -> bool:
        return any(p.provenance in {"human", "resolution"} for p in self.same)

    def sentence(self, service: str | None) -> str | None:
        """One plain sentence for the report, or None when nothing similar was found."""
        if self.same:
            times = "once" if len(self.same) == 1 else f"{len(self.same)} times"
            who = " A person confirmed the earlier diagnosis." if self.confirmed_by_a_person else ""
            return (
                f"The same kind of fault in {service} has happened {times} before: "
                f"{self.same[0].root_cause}{who} A fault that comes back needs a lasting fix."
            )
        if self.related:
            first = self.related[0]
            return f"A related past incident in {first.service}: {first.root_cause}"
        return None


def compare(
    service: str | None,
    category: RootCauseCategory | None,
    past: Iterable[Precedent],
) -> Recurrence:
    """Sort the past incidents into the same fault and related ones, most similar first."""
    same: list[Precedent] = []
    related: list[Precedent] = []
    wanted = category.value if category is not None else None
    for precedent in sorted(past, key=lambda p: p.score, reverse=True):
        same_service = service is not None and precedent.service == service
        same_kind = wanted is not None and precedent.category == wanted
        if same_service and same_kind:
            same.append(precedent)
        elif same_service or same_kind:
            related.append(precedent)
    return Recurrence(same=tuple(same[:MAX_SHOWN]), related=tuple(related[:MAX_SHOWN]))


__all__ = ["Precedent", "Recurrence", "compare"]
