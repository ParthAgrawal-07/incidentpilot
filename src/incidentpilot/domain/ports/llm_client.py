"""Port: a language model that answers with structured output."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from incidentpilot.domain.llm import LLMRequest, LLMResponse


class LLMClient(Protocol):
    """Answer a request with a reply parsed into ``request.schema_``.

    Implementations choose the model for ``request.task``, retry and fall back as they see
    fit, and raise LLMUnavailableError or LLMRequestError (both carry what was spent) when
    they cannot produce a valid reply.
    """

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]: ...
