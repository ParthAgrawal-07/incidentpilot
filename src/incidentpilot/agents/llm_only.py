"""LlmOnlyBaseline: one model call that sees only the alert (IP-37).

The bottom rung of the benchmark's component ladder above the fixed alert-only rule: it
measures what a model guesses from the alert alone, so the rungs above it show what tools,
specialised agents, the critic and retrieval add. It has no evidence, so its hypotheses are
kept without citations and scored on service and category only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import quote_untrusted
from incidentpilot.agents.single_agent import DEMO_SERVICES, BaselineResult, Hypothesis
from incidentpilot.domain.llm import LLMError, LLMRequest, LLMTask, Message, TokenUsage
from incidentpilot.domain.models import Alert
from incidentpilot.domain.ports.llm_client import LLMClient

PROMPT = "llm_only"


class Answer(BaseModel):
    """The model's reply: its hypotheses, most likely first."""

    model_config = ConfigDict(frozen=True)

    answer: list[Hypothesis] = Field(default_factory=list)


@dataclass
class LlmOnlyBaseline:
    """One prompt, the alert, no tools."""

    llm: LLMClient
    prompts: PromptRegistry = field(default_factory=PromptRegistry)
    temperature: float = 0.0

    async def investigate(self, alert: Alert) -> BaselineResult:
        """The model's guesses for one alert. An LLM failure ends with no hypotheses."""
        prompt = self.prompts.get(PROMPT)
        request = LLMRequest(
            task=LLMTask.PLAN,
            messages=(
                Message(role="system", content=prompt.render(services=", ".join(DEMO_SERVICES))),
                Message(role="user", content=quote_untrusted(alert.model_dump_json())),
            ),
            schema=Answer,
            temperature=self.temperature,
            prompt=prompt.ref,
        )
        try:
            response = await self.llm.complete(request)
        except LLMError as exc:
            return _result(prompt.ref, (), exc.usage, exc.cost_usd, error=str(exc))
        ranked = sorted(response.value.answer, key=lambda h: h.confidence, reverse=True)
        hypotheses = tuple(h.model_copy(update={"citations": []}) for h in ranked[:3])
        return _result(prompt.ref, hypotheses, response.usage, response.cost_usd)


def _result(
    prompt: str,
    hypotheses: tuple[Hypothesis, ...],
    usage: TokenUsage,
    cost: Decimal,
    error: str | None = None,
) -> BaselineResult:
    return BaselineResult(
        hypotheses=hypotheses,
        cited=frozenset(),
        evidence={},
        usage=usage,
        cost_usd=cost,
        turns=1,
        tool_calls=0,
        prompt=prompt,
        error=error,
    )
