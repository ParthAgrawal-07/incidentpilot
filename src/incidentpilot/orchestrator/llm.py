"""Charge every LLM call to the run's budget, and never ask for more tokens than are left."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel

from incidentpilot.domain.budget import BudgetExceededError, BudgetLimit, Usage
from incidentpilot.domain.llm import LLMError, LLMRequest, LLMResponse, TokenUsage
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.orchestrator.budget_tracker import BudgetTracker


class BudgetedLLMClient:
    """An LLMClient that charges tokens and dollars to a BudgetTracker.

    Wrap the shared client once per step: ``BudgetedLLMClient(llm, ctx.budget)``.

    - Before a call: refuse when no tokens are left, and lower ``max_tokens`` to what is left.
    - After a call: charge everything every attempt used, failed ones included, then re-raise
      the call's error if it had one. Charging raises BudgetExceededError when the call pushed
      the run past a limit; the scheduler then ends the run PARTIAL.
    """

    def __init__(self, inner: LLMClient, budget: BudgetTracker) -> None:
        self._inner = inner
        self._budget = budget

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        estimated_prompt = sum(len(m.content) for m in request.messages) // 4
        async with self._budget.reserve(request.max_tokens + estimated_prompt):
            return await self._complete(request)

    async def _complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        usage = self._budget.usage()
        cap = self._budget.budget.max_cost_usd
        if cap is not None and usage.cost_usd >= cap:
            raise BudgetExceededError(BudgetLimit.COST, usage)
        remaining = self._budget.remaining_tokens()
        if remaining == 0:
            raise BudgetExceededError(BudgetLimit.TOKENS, self._budget.usage())
        if remaining is not None and request.max_tokens > remaining:
            request = request.model_copy(update={"max_tokens": remaining})
        try:
            response = await self._inner.complete(request)
        except LLMError as exc:
            self._charge(exc.usage, exc.cost_usd)
            raise
        self._charge(response.usage, response.cost_usd)
        return response

    def _charge(self, usage: TokenUsage, cost_usd: Decimal) -> None:
        spent = Usage(tokens=usage.total_tokens, cost_usd=cost_usd)
        if spent.tokens or spent.cost_usd:
            self._budget.charge(spent)
