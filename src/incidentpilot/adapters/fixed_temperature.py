"""FixedTemperatureLLM: one sampling temperature for every call (the benchmark uses 0)."""

from __future__ import annotations

from pydantic import BaseModel

from incidentpilot.domain.llm import LLMRequest, LLMResponse
from incidentpilot.domain.ports.llm_client import LLMClient


class FixedTemperatureLLM:
    """Wraps an LLMClient and replaces each request's temperature with a fixed one.

    Agents pick their own temperatures (0.2 for summaries, 0 for the critic and fixes); a
    benchmark wants every call at the same temperature so repeated runs are comparable.
    """

    def __init__(self, inner: LLMClient, temperature: float) -> None:
        self._inner = inner
        self.temperature = temperature

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        fixed = request.model_copy(update={"temperature": self.temperature})
        return await self._inner.complete(fixed)
