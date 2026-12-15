"""FakeLLM: a scripted LLMClient for tests and offline runs. No network, no key."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from incidentpilot.domain.llm import (
    Attempt,
    LLMError,
    LLMRequest,
    LLMResponse,
    LLMTask,
    ModelPrice,
    TokenUsage,
)

Reply = BaseModel | Mapping[str, Any] | LLMError
Responder = Callable[[LLMRequest[Any]], Reply]

FREE = ModelPrice(input_per_mtok=Decimal(0), output_per_mtok=Decimal(0))


class FakeLLM:
    """Answers each task from a queue of scripted replies, or from a responder function.

    A reply may be a model instance, a dict (validated against the request's schema), or an
    LLMError to raise. Every request is kept in ``requests`` so tests can check prompts.
    """

    def __init__(
        self,
        replies: Mapping[LLMTask, list[Reply]] | None = None,
        *,
        responder: Responder | None = None,
        model: str = "fake",
        usage: TokenUsage | None = None,
        price: ModelPrice = FREE,
    ) -> None:
        self._queues: defaultdict[LLMTask, deque[Reply]] = defaultdict(deque)
        for task, items in (replies or {}).items():
            self._queues[task].extend(items)
        self._responder = responder
        self.model = model
        self.usage = usage or TokenUsage(prompt_tokens=100, completion_tokens=50)
        self.price = price
        self.requests: list[LLMRequest[Any]] = []

    def reply(self, task: LLMTask, *replies: Reply) -> None:
        """Queue more replies for a task."""
        self._queues[task].extend(replies)

    def pending(self, task: LLMTask) -> int:
        """Replies still queued for a task."""
        return len(self._queues[task])

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        self.requests.append(request)
        reply = self._next(request)
        if isinstance(reply, LLMError):
            raise reply
        data = reply.model_dump() if isinstance(reply, BaseModel) else reply
        value = request.schema_.model_validate(data)
        attempt = Attempt(
            model=self.model,
            outcome="ok",
            usage=self.usage,
            cost_usd=self.price.cost(self.usage),
        )
        return LLMResponse[T](value=value, model=self.model, attempts=(attempt,))

    def _next(self, request: LLMRequest[Any]) -> Reply:
        queue = self._queues[request.task]
        if queue:
            return queue.popleft()
        if self._responder is not None:
            return self._responder(request)
        msg = f"FakeLLM has no reply queued for task {request.task}"
        raise LookupError(msg)
