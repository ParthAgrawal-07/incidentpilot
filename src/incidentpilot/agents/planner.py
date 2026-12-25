"""The planner: turns an alert into a validated investigation graph.

It asks the model for a plan, checks it with the domain (``build_graph``), and on a bad plan
asks once more with the error. If the second plan is also bad, or the model cannot be reached,
it uses the domain's default plan, so an investigation always starts (ADR-0013).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from opentelemetry import trace
from pydantic import BaseModel, ConfigDict

from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import quote_untrusted
from incidentpilot.domain.budget import Budget, BudgetExceededError, Usage
from incidentpilot.domain.catalog import ServiceCatalog
from incidentpilot.domain.early_exit import with_early_review
from incidentpilot.domain.graph import TaskGraph
from incidentpilot.domain.llm import LLMError, LLMRequest, LLMResponse, LLMTask, Message
from incidentpilot.domain.memory import PastIncident
from incidentpilot.domain.models import Alert
from incidentpilot.domain.plan import (
    PLAN_ACTION,
    PLAN_WALL_S,
    PlanError,
    PlanSpec,
    StepKind,
    build_graph,
    default_plan,
)
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ranking import RankingContext
from incidentpilot.domain.review import with_review
from incidentpilot.domain.run import Run, StepResult
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import StepContext
from incidentpilot.orchestrator.llm import BudgetedLLMClient

logger = logging.getLogger(__name__)

PROMPT_NAME = "planner"


class PlanSource(StrEnum):
    """Where the graph came from."""

    TEMPLATE = "template"
    MODEL = "model"
    """The model's first plan was valid."""
    RETRY = "retry"
    """The first plan was invalid; the second one was valid."""
    FALLBACK = "fallback"
    """The model gave no valid plan; the domain's default plan was used."""


class Plan(BaseModel):
    """A validated graph plus how it was made and what making it cost."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    graph: TaskGraph
    source: PlanSource
    prompt: str
    """Prompt version used, e.g. ``planner/v1``."""
    rationale: str
    problems: tuple[str, ...] = ()
    """Why earlier plans were rejected, oldest first."""
    usage: Usage = Usage()
    similar_incidents: tuple[str, ...] = ()
    """Ids of the past incidents shown to the model (IP-18), most similar first."""

    def start_run(
        self,
        created_at: datetime,
        budget: Budget | None = None,
        incident_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> Run:
        """A new run for this graph that records the prompt and has the planning cost charged."""
        run = Run.create(
            self.graph,
            created_at=created_at,
            budget=budget,
            incident_id=incident_id,
            prompts=(self.prompt,),
            run_id=run_id,
        )
        return run.charge(self.usage)


def _spent(response: LLMResponse[PlanSpec] | LLMError) -> Usage:
    return Usage(tokens=response.usage.total_tokens, cost_usd=response.cost_usd)


class Planner:
    """Plans investigations. One instance can serve many alerts."""

    def __init__(
        self,
        llm: LLMClient,
        prompts: PromptRegistry,
        *,
        max_steps: int = 8,
        prompt_version: int | None = None,
        review: bool = True,
        memory: IncidentMemory | None = None,
        similar_limit: int = 3,
        template_alerts: frozenset[str] = frozenset(),
        early_exit_confidence: float | None = None,
    ) -> None:
        if max_steps < 1:
            msg = f"max_steps must be at least 1, got {max_steps}"
            raise ValueError(msg)
        self._llm = llm
        self._prompts = prompts
        self._max_steps = max_steps
        self._prompt_version = prompt_version
        self._review = review
        self._memory = memory
        self._similar_limit = similar_limit
        self._template_alerts = template_alerts
        self._early_exit_confidence = early_exit_confidence
        """With parallel_early_exit on (v2), the early critic's bar (ADR-0032); None is v1."""

    async def plan(
        self, alert: Alert, catalog: ServiceCatalog, budget: Budget | None = None
    ) -> Plan:
        if alert.name in self._template_alerts:
            spec = default_plan(alert, catalog, self._max_steps)
            return Plan(
                graph=self._finish(
                    build_graph(spec, alert, catalog, self._max_steps), alert, catalog
                ),
                source=PlanSource.TEMPLATE,
                prompt="template/v1",
                rationale=spec.rationale,
            )
        if budget is None:
            return await self._plan(alert, catalog, self._llm)
        tracker = BudgetTracker(budget, Usage(), time.monotonic)
        plan = await self.plan_within(alert, catalog, tracker, budget.max_wall_s)
        return plan.model_copy(update={"usage": tracker.usage()})

    async def plan_within(
        self,
        alert: Alert,
        catalog: ServiceCatalog,
        tracker: BudgetTracker,
        max_wall_s: float | None,
    ) -> Plan:
        """Plan while charging every model call to ``tracker``. The default plan is used when
        the budget or ``max_wall_s`` runs out, so this always returns a plan."""
        if alert.name in self._template_alerts:
            return await self.plan(alert, catalog)
        if tracker.exhausted() is None:
            try:
                async with asyncio.timeout(max_wall_s):
                    return await self._plan(alert, catalog, BudgetedLLMClient(self._llm, tracker))
            except (BudgetExceededError, TimeoutError):
                pass
        fallback = default_plan(alert, catalog, self._max_steps)
        return Plan(
            graph=self._finish(
                build_graph(fallback, alert, catalog, self._max_steps), alert, catalog
            ),
            source=PlanSource.FALLBACK,
            prompt=self._prompts.get(PROMPT_NAME, self._prompt_version).ref,
            rationale=fallback.rationale,
            problems=("planning budget exhausted",),
        )

    async def _plan(self, alert: Alert, catalog: ServiceCatalog, llm: LLMClient) -> Plan:
        """A validated plan for the alert. Never raises for a bad model reply."""
        similar = await self._similar(alert)
        seen = tuple(p.id for p in similar)
        prompt = self._prompts.get(PROMPT_NAME, self._prompt_version)
        services = sorted({*catalog.names, alert.service})
        system = prompt.render(
            kinds=", ".join(kind.value for kind in StepKind),
            services=", ".join(services),
            max_steps=str(self._max_steps),
        )
        messages = [
            Message(role="system", content=system),
            Message(role="user", content=_describe(alert, catalog, similar)),
        ]
        problems: list[str] = []
        usage = Usage()
        for source in (PlanSource.MODEL, PlanSource.RETRY):
            try:
                response = await llm.complete(
                    LLMRequest(
                        task=LLMTask.PLAN,
                        messages=tuple(messages),
                        schema=PlanSpec,
                        prompt=prompt.ref,
                    )
                )
            except LLMError as exc:
                usage += _spent(exc)
                problems.append(f"the model call failed: {exc}")
                break
            usage += _spent(response)
            spec = response.value
            try:
                graph = build_graph(spec, alert, catalog, self._max_steps)
            except PlanError as exc:
                problems.append(str(exc))
                logger.warning("planner: rejected plan for %s: %s", alert.name, exc)
                messages += [
                    Message(role="assistant", content=spec.model_dump_json()),
                    Message(
                        role="user",
                        content=f"That plan is invalid: {exc}. Reply with a corrected plan "
                        "in the same JSON shape.",
                    ),
                ]
                continue
            return Plan(
                graph=self._finish(graph, alert, catalog, similar),
                source=source,
                prompt=prompt.ref,
                rationale=spec.rationale,
                problems=tuple(problems),
                usage=usage,
                similar_incidents=seen,
            )
        logger.warning(
            "planner: falling back to the default plan for %s after: %s",
            alert.name,
            "; ".join(problems),
        )
        fallback = default_plan(alert, catalog, self._max_steps)
        return Plan(
            graph=self._finish(
                build_graph(fallback, alert, catalog, self._max_steps), alert, catalog, similar
            ),
            source=PlanSource.FALLBACK,
            prompt=prompt.ref,
            rationale=fallback.rationale,
            problems=tuple(problems),
            usage=usage,
            similar_incidents=seen,
        )

    async def _similar(self, alert: Alert) -> list[PastIncident]:
        """Past incidents like this alert; none when there is no memory or it fails."""
        if self._memory is None or self._similar_limit < 1:
            return []
        try:
            return await self._memory.similar(alert, self._similar_limit)
        except Exception:  # memory is a hint, never a reason to fail planning
            logger.warning("planner: incident memory failed for %s", alert.name, exc_info=True)
            return []

    def _finish(
        self,
        graph: TaskGraph,
        alert: Alert,
        catalog: ServiceCatalog,
        similar: Sequence[PastIncident] = (),
    ) -> TaskGraph:
        """The investigation graph, plus the critic's review step unless review is off. The
        review step carries what the ranking needs about this incident (ADR-0028) and the past
        incidents its report is compared with (ADR-0045)."""
        if not self._review:
            return graph
        reviewed = with_review(
            graph, RankingContext.of(alert, catalog), [p.precedent() for p in similar]
        )
        if self._early_exit_confidence is None:
            return reviewed
        return with_early_review(reviewed, alert.service, self._early_exit_confidence)


class PlanAgent:
    """Runs a run's first step: plans the investigation and adds its steps (ADR-0051).

    Planning calls the model, so it happens in a worker like every other model call. The API
    only saves and queues a run with this one step.
    """

    action = PLAN_ACTION

    def __init__(self, planner: Planner, catalog: ServiceCatalog) -> None:
        self._planner = planner
        self._catalog = catalog

    async def __call__(self, ctx: StepContext) -> StepResult:
        alert = Alert.model_validate(ctx.step.inputs["alert"])
        plan = await self._planner.plan_within(alert, self._catalog, ctx.budget, PLAN_WALL_S)
        logger.info(
            "planned run %s for %s on %s (%s plan, %d steps)",
            ctx.run_id,
            alert.name,
            alert.service,
            plan.source,
            len(plan.graph.steps),
        )
        span = trace.get_current_span()
        span.set_attribute("incidentpilot.plan.source", plan.source.value)
        span.set_attribute("incidentpilot.plan.steps", len(plan.graph.steps))
        return StepResult(
            output={
                "source": plan.source.value,
                "prompt": plan.prompt,
                "rationale": plan.rationale,
                "problems": list(plan.problems),
                "similar_incidents": list(plan.similar_incidents),
            },
            new_steps=plan.graph.steps,
        )


def _describe(alert: Alert, catalog: ServiceCatalog, similar: Sequence[PastIncident] = ()) -> str:
    """The user message: the alert, the catalog and any similar past incidents, as JSON."""
    services = [
        {
            "name": name,
            "description": catalog.get(name).description,
            "calls": list(catalog.dependencies(name)),
        }
        for name in catalog.names
    ]
    payload: dict[str, object] = {"alert": alert.model_dump(mode="json"), "services": services}
    if similar:
        payload["similar_past_incidents"] = [
            {
                "alert": p.alert,
                "service": p.service,
                "summary": p.summary,
                "root_cause": p.root_cause,
                "similarity": p.score,
                "provenance": p.provenance,
            }
            for p in similar
        ]
    return quote_untrusted(json.dumps(payload))
