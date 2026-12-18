"""SingleAgentBaseline: one model, one prompt, every tool (IP-19, ADR-0021).

The benchmark compares IncidentPilot's planner, investigators and critic against this
baseline. It sees the same alert, calls the same tools through the same ToolPort and guard,
and is scored by the same scorer. What it lacks is the structure: no plan, no specialised
agents running in parallel, no critic. The model decides each turn whether to call tools or to
answer, for at most ``max_turns`` turns; the last turn must answer.

Hypotheses are grounded the same way findings are: citations a tool never returned are
dropped, and a hypothesis left with none is thrown away.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from incidentpilot.agents.guard import ToolResultGuard, default_guard
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import quote_untrusted
from incidentpilot.domain.findings import Evidence, RootCauseCategory
from incidentpilot.domain.llm import LLMError, LLMRequest, LLMTask, Message, TokenUsage
from incidentpilot.domain.models import Alert
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.tool_port import ToolPort
from incidentpilot.domain.tools import ToolCallError

logger = logging.getLogger(__name__)

PROMPT = "single_agent"
DEMO_SERVICES = ("gateway", "orders", "payments", "inventory")


class ToolRequest(BaseModel):
    """One tool call the model asks for."""

    model_config = ConfigDict(frozen=True)

    tool: str = Field(min_length=1)
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class Hypothesis(BaseModel):
    """One candidate root cause, with the evidence ids behind it."""

    model_config = ConfigDict(frozen=True)

    claim: str = Field(min_length=1)
    service: str = Field(min_length=1)
    category: RootCauseCategory | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    citations: list[str] = Field(default_factory=list)


class Turn(BaseModel):
    """What the model returns each turn: tool calls, or the answer."""

    model_config = ConfigDict(frozen=True)

    tool_calls: list[ToolRequest] = Field(default_factory=list)
    answer: list[Hypothesis] | None = None


@dataclass(frozen=True)
class BaselineResult:
    """What the baseline concluded and what it spent."""

    hypotheses: tuple[Hypothesis, ...]
    """Grounded hypotheses, most confident first (at most 3)."""
    cited: frozenset[str]
    """Every evidence id the answer cited, valid or not."""
    evidence: dict[str, Evidence]
    """Every evidence item the tools returned, by id."""
    usage: TokenUsage
    cost_usd: Decimal
    turns: int
    tool_calls: int
    prompt: str
    error: str | None = None

    @property
    def supported(self) -> frozenset[str]:
        """Cited ids that a tool actually returned."""
        return frozenset(i for i in self.cited if i in self.evidence)


@dataclass
class SingleAgentBaseline:
    """The one-prompt baseline. Needs only an LLMClient and a ToolPort."""

    llm: LLMClient
    tools: ToolPort
    prompts: PromptRegistry = field(default_factory=PromptRegistry)
    guard: ToolResultGuard = field(default_factory=default_guard)
    max_turns: int = 6
    max_calls_per_turn: int = 4
    max_evidence_shown: int = 40
    temperature: float = 0.0

    async def investigate(self, alert: Alert) -> BaselineResult:
        """Investigate one alert. LLM failures end the run with what was found so far."""
        specs = await self.tools.list_tools()
        prompt = self.prompts.get(PROMPT)
        system = prompt.render(
            services=", ".join(DEMO_SERVICES),
            max_turns=str(self.max_turns),
            max_calls=str(self.max_calls_per_turn),
            tools=json.dumps(
                [
                    {"name": s.name, "description": s.description, "input": s.input_schema}
                    for s in specs
                ],
                separators=(",", ":"),
            ),
        )
        allowed = {s.name for s in specs}
        messages = [
            Message(role="system", content=system),
            Message(role="user", content=quote_untrusted(alert.model_dump_json())),
        ]
        state = _State()
        for turn in range(1, self.max_turns + 1):
            last = turn == self.max_turns
            if last:
                messages.append(
                    Message(role="user", content="This is your last turn: give your answer now.")
                )
            try:
                response = await self.llm.complete(
                    LLMRequest(
                        task=LLMTask.PLAN,
                        messages=tuple(messages),
                        schema=Turn,
                        temperature=self.temperature,
                        prompt=prompt.ref,
                    )
                )
            except LLMError as exc:
                state.usage += exc.usage
                state.cost += exc.cost_usd
                return state.result(prompt.ref, turn, error=str(exc))
            state.usage += response.usage
            state.cost += response.cost_usd
            reply = response.value
            if reply.answer is not None or last or not reply.tool_calls:
                return state.result(prompt.ref, turn, answer=reply.answer or [])
            messages.append(Message(role="assistant", content=reply.model_dump_json()))
            shown = await self._call_tools(reply.tool_calls, allowed, state)
            messages.append(Message(role="user", content=quote_untrusted(json.dumps(shown))))
        return state.result(prompt.ref, self.max_turns)  # pragma: no cover - loop always returns

    async def _call_tools(
        self, calls: list[ToolRequest], allowed: set[str], state: _State
    ) -> list[dict[str, JsonValue]]:
        shown: list[dict[str, JsonValue]] = []
        for call in calls[: self.max_calls_per_turn]:
            state.tool_calls += 1
            if call.tool not in allowed:
                shown.append({"tool": call.tool, "error": "no such tool"})
                continue
            try:
                raw = await self.tools.call(call.tool, call.arguments)
            except ToolCallError as exc:
                shown.append({"tool": call.tool, "error": str(exc)})
                continue
            result, _ = await self.guard.screen(raw)
            items: list[JsonValue] = []
            for evidence in result.evidence()[: self.max_evidence_shown]:
                if evidence.id is not None:
                    state.evidence.setdefault(evidence.id, evidence)
                items.append(
                    {
                        "id": evidence.id,
                        "observed_at": evidence.observed_at.isoformat(),
                        "summary": evidence.summary,
                    }
                )
            shown.append(
                {
                    "tool": call.tool,
                    "query": result.query,
                    "truncated": result.truncated,
                    "items": items,
                }
            )
        return shown


@dataclass
class _State:
    usage: TokenUsage = field(default_factory=TokenUsage)
    cost: Decimal = Decimal(0)
    tool_calls: int = 0
    evidence: dict[str, Evidence] = field(default_factory=dict)

    def result(
        self,
        prompt: str,
        turns: int,
        answer: list[Hypothesis] | None = None,
        error: str | None = None,
    ) -> BaselineResult:
        cited = frozenset(c for h in answer or [] for c in h.citations)
        grounded: list[Hypothesis] = []
        for hypothesis in answer or []:
            valid = [c for c in hypothesis.citations if c in self.evidence]
            if not valid:
                logger.info("baseline: dropped uncited hypothesis %r", hypothesis.claim)
                continue
            grounded.append(hypothesis.model_copy(update={"citations": valid}))
        grounded.sort(key=lambda h: h.confidence, reverse=True)
        return BaselineResult(
            hypotheses=tuple(grounded[:3]),
            cited=cited,
            evidence=dict(self.evidence),
            usage=self.usage,
            cost_usd=self.cost,
            turns=turns,
            tool_calls=self.tool_calls,
            prompt=prompt,
            error=error,
        )
