"""BudgetedLLMClient: every call, failed or not, is charged to the run's budget."""

import asyncio
from decimal import Decimal

import pytest

from incidentpilot.adapters.fake_llm import FakeLLM, Reply
from incidentpilot.domain.budget import Budget, BudgetExceededError, BudgetLimit, Usage
from incidentpilot.domain.llm import (
    Attempt,
    LLMTask,
    LLMUnavailableError,
    ModelPrice,
    TokenUsage,
)
from incidentpilot.orchestrator import BudgetedLLMClient, BudgetTracker
from tests.support.llm import GOOD_PLAN, plan_request
from tests.support.orchestration import ManualMonotonic

PRICE = ModelPrice(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))


def tracker(budget: Budget | None = None, spent: Usage | None = None) -> BudgetTracker:
    return BudgetTracker(budget or Budget(), spent or Usage(), ManualMonotonic())


def fake(*replies: Reply, usage: TokenUsage | None = None) -> FakeLLM:
    return FakeLLM(
        {LLMTask.PLAN: list(replies)},
        usage=usage or TokenUsage(prompt_tokens=300, completion_tokens=200),
        price=PRICE,
    )


async def test_a_call_charges_its_tokens_and_cost() -> None:
    budget = tracker()

    await BudgetedLLMClient(fake(GOOD_PLAN), budget).complete(plan_request())

    assert budget.usage().tokens == 500
    assert budget.usage().cost_usd == Decimal("0.0007")  # 300 * 1 + 200 * 2, per million
    assert budget.usage().steps == 0


async def test_a_failed_call_still_charges_what_its_attempts_used() -> None:
    budget = tracker()
    failure = LLMUnavailableError(
        "down",
        (
            Attempt(
                model="m",
                outcome="bad_output",
                usage=TokenUsage(prompt_tokens=40),
                cost_usd=Decimal("0.5"),
            ),
        ),
    )

    with pytest.raises(LLMUnavailableError):
        await BudgetedLLMClient(fake(failure), budget).complete(plan_request())

    assert budget.usage().tokens == 40
    assert budget.usage().cost_usd == Decimal("0.5")


async def test_a_failure_that_spent_nothing_charges_nothing() -> None:
    # This budget is already over its step limit, so any charge at all would raise
    # BudgetExceededError and hide the LLM error.
    budget = tracker(Budget(max_steps=0), Usage(steps=1))

    with pytest.raises(LLMUnavailableError):
        await BudgetedLLMClient(fake(LLMUnavailableError("down")), budget).complete(plan_request())


async def test_a_free_model_still_charges_its_tokens() -> None:
    budget = tracker()
    llm = FakeLLM({LLMTask.PLAN: [GOOD_PLAN]}, usage=TokenUsage(prompt_tokens=30))

    await BudgetedLLMClient(llm, budget).complete(plan_request())

    assert budget.usage() == Usage(tokens=30)


async def test_max_tokens_is_lowered_to_what_is_left() -> None:
    llm = fake(GOOD_PLAN, usage=TokenUsage())
    budget = tracker(Budget(max_tokens=1000), Usage(tokens=880))

    await BudgetedLLMClient(llm, budget).complete(plan_request(max_tokens=500))

    assert llm.requests[0].max_tokens == 120


async def test_max_tokens_is_kept_when_it_fits_exactly() -> None:
    llm = fake(GOOD_PLAN, usage=TokenUsage())

    await BudgetedLLMClient(llm, tracker(Budget(max_tokens=500))).complete(
        plan_request(max_tokens=500)
    )

    assert llm.requests[0].max_tokens == 500


async def test_max_tokens_is_kept_without_a_token_limit() -> None:
    llm = fake(GOOD_PLAN, usage=TokenUsage())

    await BudgetedLLMClient(llm, tracker()).complete(plan_request(max_tokens=500))

    assert llm.requests[0].max_tokens == 500


async def test_no_call_is_made_once_the_tokens_are_gone() -> None:
    llm = fake(GOOD_PLAN)
    budget = tracker(Budget(max_tokens=1000), Usage(tokens=1000))

    with pytest.raises(BudgetExceededError) as caught:
        await BudgetedLLMClient(llm, budget).complete(plan_request())

    assert caught.value.limit is BudgetLimit.TOKENS
    assert caught.value.usage == Usage(tokens=1000)
    assert llm.requests == []


async def test_a_call_that_overspends_is_charged_then_reported() -> None:
    budget = tracker(Budget(max_cost_usd=Decimal("0.0001")))

    with pytest.raises(BudgetExceededError) as caught:
        await BudgetedLLMClient(fake(GOOD_PLAN), budget).complete(plan_request())

    assert caught.value.limit is BudgetLimit.COST
    assert budget.usage().cost_usd == Decimal("0.0007")


async def test_concurrent_calls_cannot_both_consume_last_tokens() -> None:
    budget = tracker(Budget(max_tokens=500))
    llm = fake(GOOD_PLAN)
    client = BudgetedLLMClient(llm, budget)
    async with budget.reserve(500):
        waiting = asyncio.create_task(client.complete(plan_request()))
        await asyncio.sleep(0)
        assert not llm.requests
        budget.charge(Usage(tokens=500))
    with pytest.raises(BudgetExceededError):
        await waiting
    assert not llm.requests
