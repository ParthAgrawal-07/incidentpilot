"""FakeLLM: scripted replies per task, validation against the schema, and recorded requests."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.domain.llm import LLMTask, LLMUnavailableError, ModelPrice, TokenUsage
from tests.support.llm import GOOD_PLAN, Plan, plan_request


async def test_replies_come_back_in_order_per_task() -> None:
    fake = FakeLLM({LLMTask.PLAN: [GOOD_PLAN, Plan(hypothesis="second", steps=[])]})

    first = await fake.complete(plan_request())
    second = await fake.complete(plan_request())

    assert first.value == Plan.model_validate(GOOD_PLAN)
    assert second.value.hypothesis == "second"
    assert fake.pending(LLMTask.PLAN) == 0
    assert len(fake.requests) == 2


async def test_a_queued_error_is_raised() -> None:
    fake = FakeLLM()
    fake.reply(LLMTask.FIX, LLMUnavailableError("down"))

    with pytest.raises(LLMUnavailableError, match=r"^down$"):
        await fake.complete(plan_request(LLMTask.FIX))


async def test_a_reply_that_does_not_fit_the_schema_fails_like_a_real_one_would() -> None:
    fake = FakeLLM({LLMTask.PLAN: [{"hypothesis": 1}]})

    with pytest.raises(ValidationError):
        await fake.complete(plan_request())


async def test_the_responder_answers_when_nothing_is_queued() -> None:
    fake = FakeLLM(responder=lambda request: {"hypothesis": request.task.value, "steps": []})

    response = await fake.complete(plan_request(LLMTask.CRITIQUE))

    assert response.value.hypothesis == "critique"


async def test_nothing_scripted_is_an_error() -> None:
    with pytest.raises(LookupError, match=r"^FakeLLM has no reply queued for task summarize$"):
        await FakeLLM().complete(plan_request(LLMTask.SUMMARIZE))


async def test_usage_and_cost_are_reported() -> None:
    fake = FakeLLM(
        {LLMTask.PLAN: [GOOD_PLAN]},
        model="fake-big",
        usage=TokenUsage(prompt_tokens=1_000_000),
        price=ModelPrice(input_per_mtok=Decimal(2), output_per_mtok=Decimal(0)),
    )

    response = await fake.complete(plan_request())

    assert response.model == "fake-big"
    assert response.usage == TokenUsage(prompt_tokens=1_000_000)
    assert response.cost_usd == Decimal(2)


async def test_defaults_are_free_with_a_small_usage() -> None:
    fake = FakeLLM({LLMTask.PLAN: [GOOD_PLAN]})

    response = await fake.complete(plan_request())

    assert response.model == "fake"
    assert response.usage == TokenUsage(prompt_tokens=100, completion_tokens=50)
    assert response.cost_usd == Decimal(0)
