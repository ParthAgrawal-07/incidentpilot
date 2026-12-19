"""The component ladder (IP-37): systems that change one part of the pipeline."""

from __future__ import annotations

import uuid

import pytest

from benchmark.ablations import (
    CORE_VARIANTS,
    LLM_ONLY,
    CoreDiagnoser,
    CoreVariant,
    ladder,
)
from benchmark.catalog import Catalog
from benchmark.diagnosers import BaselineDiagnoser, by_name
from incidentpilot.api.schemas import Report
from incidentpilot.config import ALL_OPTIMIZATIONS
from incidentpilot.domain.memory import PastIncident
from incidentpilot.domain.models import Alert
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.run import RunStatus
from tests.benchmark.test_bench import Clock, alerted, catalog, report

__all__ = ["catalog"]  # the module-scoped fixture, shared with test_bench


class NoMemory:
    async def remember(self, incident: PastIncident) -> None:
        return None

    async def similar(self, alert: Alert, limit: int) -> list[PastIncident]:
        return []


class Spy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, CoreVariant, IncidentMemory | None]] = []

    async def __call__(
        self, alert: Alert, variant: CoreVariant, memory: IncidentMemory | None
    ) -> Report:
        self.calls.append((alert.service, variant, memory))
        return Report.model_validate(report(uuid.uuid4(), RunStatus.SUCCEEDED, complete=True))


def variant(name: str) -> CoreVariant:
    return next(v for v in CORE_VARIANTS if v.name == name)


def test_each_rung_changes_exactly_one_thing_from_core() -> None:
    core = variant("core")
    assert (core.review, core.memory, core.runbook_search) == (True, False, "hybrid")
    assert core.optimizations == frozenset()  # core is always v1
    fields = ("review", "memory", "runbook_search", "optimizations")
    changed = {
        v.name: {f for f in fields if getattr(v, f) != getattr(core, f)}
        for v in CORE_VARIANTS
        if v is not core
    }
    assert changed == {
        "core-no-critic": {"review"},
        "core-keyword-search": {"runbook_search"},
        "core-memory": {"memory"},
        # v2 differs only in its optimizations, once this build has any (ADR-0031)
        "core-v2": {"optimizations"} if ALL_OPTIMIZATIONS else set(),
    }
    assert variant("core-v2").optimizations == ALL_OPTIMIZATIONS


def test_a_core_rung_scores_its_report_like_the_other_systems(catalog: Catalog) -> None:
    spy, clock = Spy(), Clock()
    result = alerted(catalog.get("payments-error-rate"))

    out = CoreDiagnoser(variant("core-no-critic"), investigate=spy, monotonic=clock.monotonic)
    diagnosis = out.diagnose(result, 2)

    assert out.name == "core-no-critic"
    assert [(s, v.name, m) for s, v, m in spy.calls] == [("payments", "core-no-critic", None)]
    assert (diagnosis.system, diagnosis.repeat, diagnosis.status) == ("core-no-critic", 2, "ok")
    assert diagnosis.candidates


def test_memory_is_off_except_in_core_memory_where_one_memory_serves_every_scenario(
    catalog: Catalog,
) -> None:
    built: list[IncidentMemory] = []

    def factory() -> IncidentMemory:
        built.append(NoMemory())
        return built[-1]

    result = alerted(catalog.get("payments-error-rate"))
    plain, remembering = Spy(), Spy()
    CoreDiagnoser(variant("core"), investigate=plain, memory_factory=factory).diagnose(result, 1)
    rung = CoreDiagnoser(variant("core-memory"), investigate=remembering, memory_factory=factory)
    rung.diagnose(result, 1)
    rung.diagnose(result, 2)

    assert plain.calls[0][2] is None
    assert len(built) == 1
    assert [m for *_, m in remembering.calls] == [built[0], built[0]]


def test_a_crash_is_that_repeat_s_result(catalog: Catalog) -> None:
    async def crashing(alert: Alert, variant: CoreVariant, memory: IncidentMemory | None) -> Report:
        raise RuntimeError("GROQ_API_KEY is not set")

    result = alerted(catalog.get("payments-error-rate"))
    out = CoreDiagnoser(variant("core"), investigate=crashing).diagnose(result, 1)

    assert out.status == "error"
    assert out.error is not None
    assert "GROQ_API_KEY" in out.error


def test_the_ladder_is_selectable_by_name() -> None:
    names = [LLM_ONLY, *(v.name for v in CORE_VARIANTS)]
    systems = by_name(names, "http://unused")
    assert [s.name for s in systems] == names
    assert isinstance(systems[0], BaselineDiagnoser)
    assert set(ladder()) == set(names)


@pytest.mark.parametrize("name", [v.name for v in CORE_VARIANTS])
def test_every_core_rung_builds_a_fresh_diagnoser(name: str) -> None:
    first, second = ladder()[name](), ladder()[name]()
    assert first is not second
