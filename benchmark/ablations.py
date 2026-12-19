"""Component baselines (IP-37): IncidentPilot's own pipeline with one part changed.

Every ``core-*`` system runs the real planner, investigators, critic and ``DagScheduler`` in
the bench process, with the product's settings at temperature 0, so the rungs differ from
``core`` in exactly one thing. Incident memory is off in all of them except ``core-memory``,
where it is the variable: there one memory lives for the whole bench run, so later scenarios
can draw on earlier ones. ``llm-only`` is one model call with the alert and no tools.

``core`` measures the same thing as ``multi-agent`` (which goes through the API) without the
API process; compare the rungs with ``core``, not with ``multi-agent``.

``core`` is always v1: it runs with no v2 optimization, whatever the environment says.
``core-v2`` is the same pipeline with every optimization this build knows (IP-24, ADR-0031);
``make bench-compare`` scores the two side by side.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Literal

from benchmark.diagnosers import BaselineDiagnoser, alert_of, from_report
from benchmark.runner import ScenarioResult
from benchmark.scoring import Diagnosis
from incidentpilot.adapters.cache import InMemoryCache
from incidentpilot.agents.single_agent import BaselineResult
from incidentpilot.api.schemas import Report
from incidentpilot.config import ALL_OPTIMIZATIONS, Optimization
from incidentpilot.domain.models import Alert
from incidentpilot.domain.ports.incident_memory import IncidentMemory

LLM_ONLY = "llm-only"
CORE = "core"
CORE_V2 = "core-v2"


@dataclass(frozen=True)
class CoreVariant:
    """One rung: the full pipeline unless a field says otherwise."""

    name: str
    review: bool = True
    """Run the critic's review step after the investigators."""
    memory: bool = False
    """Remember each diagnosed scenario and show similar ones to the planner."""
    runbook_search: Literal["hybrid", "keyword"] = "hybrid"
    """hybrid retrieval (IP-18) or the earlier keyword-only runbook search."""
    optimizations: frozenset[Optimization] = frozenset()
    """v2 optimizations turned on (ADR-0031). Empty is v1."""


CORE_VARIANTS: tuple[CoreVariant, ...] = (
    CoreVariant(CORE),
    CoreVariant(CORE_V2, optimizations=ALL_OPTIMIZATIONS),
    CoreVariant("core-no-critic", review=False),
    CoreVariant("core-keyword-search", runbook_search="keyword"),
    CoreVariant("core-memory", memory=True),
)


BENCH_CACHE = InMemoryCache()
"""One cache for the whole bench process, so a repeated pass can reuse the first (IP-27)."""


async def live_core(alert: Alert, variant: CoreVariant, memory: IncidentMemory | None) -> Report:
    """One diagnosis by the in-process pipeline, with the real Groq client and tool servers."""
    from incidentpilot.adapters.catalog import load_service_catalog
    from incidentpilot.adapters.clock import SystemClock
    from incidentpilot.adapters.events import LoggingEventSink
    from incidentpilot.adapters.memory import InMemoryStateStore
    from incidentpilot.agents.planner import Planner
    from incidentpilot.agents.prompts import PromptRegistry
    from incidentpilot.api.report import build_report
    from incidentpilot.bootstrap import (
        cached_llm,
        default_budget,
        injection_classifier,
        investigator_handlers,
        llm_client,
        tool_port,
    )
    from incidentpilot.config import Settings
    from incidentpilot.domain.memory import past_incident
    from incidentpilot.orchestrator.scheduler import DagScheduler
    from incidentpilot.orchestrator.tracing import TracedLLMClient

    settings = Settings(llm_temperature=0.0, optimizations=variant.optimizations)
    cache = BENCH_CACHE if settings.optimized(Optimization.CACHE) else None
    clock = SystemClock()
    events = LoggingEventSink()
    env = {"INCIDENTPILOT_REPO_RUNBOOK_SEARCH": variant.runbook_search}
    async with (
        llm_client(settings) as llm,
        tool_port(env) as tools,
        injection_classifier(settings) as screen,
    ):
        planner = Planner(
            TracedLLMClient(cached_llm(llm, settings, cache)),
            PromptRegistry(),
            max_steps=settings.plan_max_steps,
            review=variant.review,
            memory=memory,
            similar_limit=settings.similar_incidents,
            template_alerts=settings.template_alerts,
            early_exit_confidence=settings.early_exit_threshold(),
        )
        budget = default_budget(settings)
        plan = await planner.plan(alert, load_service_catalog(settings.catalog_path), budget)
        scheduler = DagScheduler(
            investigator_handlers(tools, llm, events, clock, settings, screen, cache),
            InMemoryStateStore(),
            events,
            clock,
            concurrency=settings.step_concurrency(),
        )
        finished = await scheduler.execute(plan.start_run(clock.now(), budget))
    incident = past_incident(finished) if memory is not None else None
    if memory is not None and incident is not None:
        await memory.remember(incident)
    return build_report(finished)


def bench_memory() -> IncidentMemory:
    """An in-process incident memory with the product's retrieval settings, on even when the
    environment switches incident memory off (it is the variable under test)."""
    from incidentpilot.bootstrap import incident_memory
    from incidentpilot.config import Settings

    memory = incident_memory(None, Settings(incident_memory_enabled=True))
    if memory is None:  # pragma: no cover - enabled above, so always built
        msg = "incident memory could not be built"
        raise RuntimeError(msg)
    return memory


CoreInvestigate = Callable[[Alert, CoreVariant, IncidentMemory | None], Coroutine[Any, Any, Report]]


@dataclass
class CoreDiagnoser:
    """One rung of the ladder. Scores the same way as the LangGraph system: from its report."""

    variant: CoreVariant
    investigate: CoreInvestigate = live_core
    memory_factory: Callable[[], IncidentMemory] = bench_memory
    monotonic: Callable[[], float] = time.monotonic
    _memory: IncidentMemory | None = field(default=None, init=False, repr=False)

    @property
    def name(self) -> str:
        return self.variant.name

    def diagnose(self, scenario: ScenarioResult, repeat: int) -> Diagnosis:
        if self.variant.memory and self._memory is None:
            self._memory = self.memory_factory()
        memory = self._memory if self.variant.memory else None
        started = self.monotonic()
        try:
            report = asyncio.run(self.investigate(alert_of(scenario), self.variant, memory))
        except Exception as exc:  # any failure is that repeat's result, not the bench's
            return Diagnosis(
                system=self.name,
                scenario_id=scenario.scenario_id,
                repeat=repeat,
                status="error",
                seconds=round(self.monotonic() - started, 2),
                error=repr(exc),
            )
        seconds = round(self.monotonic() - started, 2)
        return from_report(self.name, scenario, repeat, report, seconds, str(report.run_id))


async def live_llm_only(alert: Alert) -> BaselineResult:
    """The alert-only model baseline with the real Groq client, at temperature 0."""
    from incidentpilot.agents.llm_only import LlmOnlyBaseline
    from incidentpilot.bootstrap import llm_client

    async with llm_client() as llm:
        return await LlmOnlyBaseline(llm=llm, temperature=0.0).investigate(alert)


def llm_only_diagnoser() -> BaselineDiagnoser:
    return BaselineDiagnoser(investigate=live_llm_only, name=LLM_ONLY)


def ladder() -> dict[str, Callable[[], Any]]:
    """Every component baseline by name, for ``--systems``."""
    systems: dict[str, Callable[[], Any]] = {LLM_ONLY: llm_only_diagnoser}
    for variant in CORE_VARIANTS:
        systems[variant.name] = partial(CoreDiagnoser, variant)
    return systems
