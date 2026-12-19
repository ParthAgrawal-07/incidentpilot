"""InvestigatorAgent: the shared shape of every evidence-gathering agent (Template Method).

Each step of an investigation is one agent run. The base class fixes the order and the rules:

1. read the step's task (service, question, alert, time window) from its inputs;
2. ``gather``: the subclass calls its own tools through ``ToolCalls``, which refuses any tool
   outside the agent's list, publishes a ``ToolCalled`` event per call, and keeps the evidence;
3. ask the model (task SUMMARIZE, charged to the run's budget) for a summary and claims that
   cite the evidence by citation id;
4. keep only grounded claims as Findings; drop and log the rest (FR-5, ``ClaimDropped``).

Subclasses only say which tools they may use and how to gather (ADR-0014).
"""

from __future__ import annotations

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import ClassVar, final

from pydantic import JsonValue, ValidationError

from incidentpilot.agents.guard import ToolResultGuard, default_guard
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import quote_untrusted
from incidentpilot.domain.budget import BudgetExceededError, BudgetLimit
from incidentpilot.domain.events import ClaimDropped, RunEvent, ToolCalled
from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.grounding import AgentReport, ground_claims
from incidentpilot.domain.llm import LLMRequest, LLMTask, Message
from incidentpilot.domain.models import Alert
from incidentpilot.domain.plan import StepKind
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.event_sink import EventSink
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.tool_port import ToolPort
from incidentpilot.domain.run import StepResult
from incidentpilot.domain.tools import ToolCallError, ToolResult
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext
from incidentpilot.orchestrator.llm import BudgetedLLMClient
from incidentpilot.orchestrator.tracing import agent_span

logger = logging.getLogger(__name__)


class ToolNotAllowedError(NonRetryableStepError):
    """An agent tried a tool outside its own list. A bug in the agent, so never retried."""


@dataclass(frozen=True)
class AgentDeps:
    """What every investigator needs. Built once in bootstrap and shared by all agents."""

    tools: ToolPort
    llm: LLMClient
    prompts: PromptRegistry
    events: EventSink
    clock: Clock
    prompt_versions: Mapping[str, int] = field(default_factory=dict)
    """Pin a prompt version per agent kind, e.g. ``{"logs": 1}``; newest otherwise."""
    guard: ToolResultGuard = field(default_factory=default_guard)
    """Guardrails every tool result passes before an agent keeps it (ADR-0018)."""
    max_evidence: int = 60
    """Most evidence items shown to the model in one step."""
    max_evidence_chars: int = 24000
    """Most characters of evidence (with excerpts) shown to the model in one step."""
    log_templates: bool = False
    """Show log lines as mined templates, one entry per pattern (IP-26, ADR-0033)."""


@dataclass(frozen=True)
class AgentTask:
    """What one step asks an agent to do, read from the step's inputs."""

    step_id: str
    service: str
    question: str
    alert: Alert
    start: datetime
    end: datetime
    upstream: Mapping[str, str]
    """Summaries from the steps this one depends on, by step id."""

    @classmethod
    def from_context(
        cls, ctx: StepContext, now: datetime, before: timedelta, after: timedelta
    ) -> AgentTask:
        """Read the task; a step without a valid service or alert can never succeed."""
        inputs = ctx.step.inputs
        service = inputs.get("service")
        if not isinstance(service, str) or not service:
            msg = f"step {ctx.step.id!r} has no service in its inputs"
            raise NonRetryableStepError(msg)
        try:
            alert = Alert.model_validate(inputs.get("alert"))
        except ValidationError as exc:
            msg = f"step {ctx.step.id!r} has no valid alert in its inputs"
            raise NonRetryableStepError(msg) from exc
        question = inputs.get("question")
        start = alert.starts_at - before
        end = min(now, alert.starts_at + after)
        if end <= start:
            end = alert.starts_at + after
        upstream = {
            step_id: summary
            for step_id, output in ctx.upstream.items()
            if isinstance(summary := output.get("summary"), str) and summary
        }
        return cls(
            step_id=ctx.step.id,
            service=service,
            question=question if isinstance(question, str) else "",
            alert=alert,
            start=start,
            end=end,
            upstream=upstream,
        )


class ToolCalls:
    """The only way an agent reaches its tools during ``gather``."""

    def __init__(self, agent: InvestigatorAgent, ctx: StepContext, allowed: frozenset[str]) -> None:
        self._agent = agent
        self._ctx = ctx
        self._allowed = allowed
        self.results: list[ToolResult] = []
        self.errors: list[ToolCallError] = []

    async def batch(self, tool: str, requests: list[dict[str, JsonValue]]) -> None:
        """At most four concurrent calls, merging results in request order."""
        self._check_allowed(tool)
        for start in range(0, len(requests), 4):
            batch = requests[start : start + 4]
            slots = [ToolCalls(self._agent, self._ctx, self._allowed) for _ in batch]
            try:
                async with asyncio.TaskGroup() as group:
                    for slot, args in zip(slots, batch, strict=True):
                        group.create_task(slot.call(tool, args))
            except ExceptionGroup as failed:
                # The scheduler decides on retries by the error's type, so raise the error
                # itself, as a sequential call would, not the group that wraps it.
                raise failed.exceptions[0] from None
            for slot in slots:
                self.results.extend(slot.results)
                self.errors.extend(slot.errors)

    def _check_allowed(self, tool: str) -> None:
        if tool not in self._allowed:
            msg = f"{type(self._agent).__name__} may not call {tool!r}"
            raise ToolNotAllowedError(msg)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult | None:
        """Call one tool. Returns None (and records the error) if the call failed."""
        self._check_allowed(tool)
        try:
            result = await self._agent.deps.tools.call(tool, arguments)
        except ToolCallError as exc:
            self.errors.append(exc)
            logger.warning("step %s: tool call failed: %s", self._ctx.step.id, exc)
            await self._agent.emit(
                ToolCalled(
                    run_id=self._ctx.run_id,
                    at=self._agent.deps.clock.now(),
                    step_id=self._ctx.step.id,
                    tool=tool,
                    error=str(exc),
                )
            )
            return None
        result, guarded = await self._agent.deps.guard.screen(result)
        if guarded.withheld:
            logger.warning(
                "step %s: %s: withheld %d item(s): %s",
                self._ctx.step.id,
                tool,
                guarded.withheld,
                "; ".join(guarded.flags),
            )
        self.results.append(result)
        await self._agent.emit(
            ToolCalled(
                run_id=self._ctx.run_id,
                at=self._agent.deps.clock.now(),
                step_id=self._ctx.step.id,
                tool=tool,
                items=len(result.items),
                truncated=result.truncated,
                redacted=guarded.redactions,
                withheld=guarded.withheld,
            )
        )
        return result


class InvestigatorAgent(ABC):
    """Base class of the logs, metrics and code agents. Subclasses implement ``gather``."""

    kind: ClassVar[StepKind]
    tools: ClassVar[frozenset[str]]
    """The only tools this agent may call."""
    window_before: ClassVar[timedelta] = timedelta(minutes=15)
    window_after: ClassVar[timedelta] = timedelta(minutes=10)

    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps

    @property
    def action(self) -> str:
        """The step action this agent handles, e.g. ``logs_agent``."""
        return self.kind.action

    @abstractmethod
    async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
        """Call this agent's tools for the task. Failed calls are recorded, not raised."""

    async def emit(self, event: RunEvent) -> None:
        """Publish an event; a failing sink never fails the step."""
        try:
            await self.deps.events.publish(event)
        except Exception:
            logger.exception("event sink failed on %s", event.kind)

    def present(
        self, evidence: list[Evidence], chars: int
    ) -> tuple[list[dict[str, JsonValue]], list[Evidence]]:
        """What the model is shown (entries) and what it may cite (evidence), within ``chars``
        characters and ``max_evidence`` entries. Every item as it is, in tool order."""
        entries: list[dict[str, JsonValue]] = []
        shown: list[Evidence] = []
        for observation in evidence:
            size = len(observation.model_dump_json())
            if size > chars:
                continue
            entries.append(evidence_entry(observation))
            shown.append(observation)
            chars -= size
            if len(shown) >= self.deps.max_evidence:
                break
        return entries, shown

    @final
    async def __call__(self, ctx: StepContext) -> StepResult:
        with agent_span(self.kind.value) as span:
            result = await self._investigate(ctx)
            span.set_attribute("incidentpilot.findings", len(result.findings))
            span.set_attribute("incidentpilot.evidence", len(result.evidence))
            prompt = result.output.get("prompt")
            if isinstance(prompt, str):
                span.set_attribute("incidentpilot.prompt", prompt)
            return result

    async def _investigate(self, ctx: StepContext) -> StepResult:
        task = AgentTask.from_context(
            ctx, self.deps.clock.now(), self.window_before, self.window_after
        )
        calls = ToolCalls(self, ctx, self.tools)
        await self.gather(task, calls)
        if calls.errors and not calls.results:
            raise calls.errors[0]  # every call failed: let the scheduler retry the step
        evidence: dict[str, Evidence] = {}
        for result in calls.results:
            for item in result.evidence():
                if item.id is not None:
                    evidence.setdefault(item.id, item)
        output: dict[str, JsonValue] = {
            "tools": [
                {
                    "tool": r.tool,
                    "query": r.query,
                    "items": len(r.items),
                    "truncated": r.truncated,
                }
                for r in calls.results
            ],
            "tool_errors": [str(e) for e in calls.errors],
            "evidence": len(evidence),
        }
        if not evidence:
            output["summary"] = f"No {self.kind.value} evidence found for {task.service}."
            return StepResult(output=output)
        prompt = self.deps.prompts.get(
            self.kind.value, self.deps.prompt_versions.get(self.kind.value)
        )
        # Bound both count and estimated prompt size. Keep the full store for audit.
        remaining = ctx.budget.remaining_tokens()
        if remaining == 0:
            raise BudgetExceededError(BudgetLimit.TOKENS, ctx.budget.usage())
        cap = self.deps.max_evidence_chars
        chars = min(cap, remaining * 3) if remaining is not None else cap
        entries, shown = self.present(list(evidence.values()), chars)
        output["shown_evidence"] = len(entries)
        if not shown:
            output["summary"] = "No evidence fits the remaining prompt budget."
            return StepResult(output=output, evidence=tuple(evidence.values()))
        request = LLMRequest(
            task=LLMTask.SUMMARIZE,
            messages=(
                Message(role="system", content=prompt.render(service=task.service)),
                Message(role="user", content=_describe(task, entries, calls.results)),
            ),
            schema=AgentReport,
            prompt=prompt.ref,
        )
        response = await BudgetedLLMClient(self.deps.llm, ctx.budget).complete(request)
        grounded = ground_claims(
            ctx.step.id, response.value, {e.id: e for e in shown if e.id is not None}, task.service
        )
        for dropped in grounded.dropped:
            logger.warning(
                "step %s: dropped claim %r: %s", ctx.step.id, dropped.claim, dropped.reason
            )
            await self.emit(
                ClaimDropped(
                    run_id=ctx.run_id,
                    at=self.deps.clock.now(),
                    step_id=ctx.step.id,
                    claim=dropped.claim,
                    reason=dropped.reason,
                )
            )
        cited = {cid for claim in response.value.claims for cid in claim.citations}
        output["citations"] = len(cited)
        output["valid_citations"] = len(cited.intersection(e.id for e in shown))
        output["summary"] = response.value.summary
        output["prompt"] = prompt.ref
        output["dropped_claims"] = len(grounded.dropped)
        return StepResult(
            output=output, findings=grounded.findings, evidence=tuple(evidence.values())
        )


def evidence_entry(item: Evidence, summary: str | None = None) -> dict[str, JsonValue]:
    """How one piece of evidence is shown to the model."""
    return {
        "id": item.id,
        "source": item.source,
        "query": item.query,
        "observed_at": item.observed_at.isoformat(),
        "summary": item.summary if summary is None else summary,
    }


def _describe(
    task: AgentTask, entries: list[dict[str, JsonValue]], results: list[ToolResult]
) -> str:
    """The user message: the task, earlier steps' summaries, and the evidence to cite, all
    quoted as untrusted data."""
    return quote_untrusted(
        json.dumps(
            {
                "question": task.question,
                "service": task.service,
                "alert": task.alert.model_dump(mode="json"),
                "window": {"start": task.start.isoformat(), "end": task.end.isoformat()},
                "earlier_findings": dict(task.upstream),
                "capped_results": [r.query for r in results if r.truncated],
                "evidence": entries,
            }
        )
    )
