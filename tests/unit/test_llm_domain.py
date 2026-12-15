"""LLM value objects: token counts, prices, requests, responses and errors."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from incidentpilot.domain.llm import (
    Attempt,
    LLMError,
    LLMRequest,
    LLMResponse,
    LLMTask,
    LLMUnavailableError,
    Message,
    ModelPrice,
    TokenUsage,
)
from tests.support.llm import Plan, plan_request

PLAN = Plan(hypothesis="h", steps=[])


def test_usage_adds_every_field_and_totals_prompt_plus_completion() -> None:
    a = TokenUsage(prompt_tokens=10, cached_prompt_tokens=4, completion_tokens=3)
    b = TokenUsage(prompt_tokens=1, cached_prompt_tokens=1, completion_tokens=2)

    total = a + b

    assert total == TokenUsage(prompt_tokens=11, cached_prompt_tokens=5, completion_tokens=5)
    assert total.total_tokens == 16


def test_usage_rejects_negative_counts() -> None:
    with pytest.raises(ValidationError):
        TokenUsage(prompt_tokens=-1)


def test_price_charges_input_and_output_per_million() -> None:
    price = ModelPrice(input_per_mtok=Decimal("0.33"), output_per_mtok=Decimal("0.71"))

    cost = price.cost(TokenUsage(prompt_tokens=1_000_000, completion_tokens=2_000_000))

    assert cost == Decimal("1.75")


def test_cached_input_is_charged_at_the_cached_rate() -> None:
    price = ModelPrice(
        input_per_mtok=Decimal("0.33"),
        cached_input_per_mtok=Decimal("0.17"),
        output_per_mtok=Decimal("0.71"),
    )

    cost = price.cost(
        TokenUsage(prompt_tokens=1000, cached_prompt_tokens=400, completion_tokens=500)
    )

    assert cost == Decimal("0.000621")


def test_cached_input_costs_the_normal_rate_when_no_cached_rate_is_known() -> None:
    price = ModelPrice(input_per_mtok=Decimal(2), output_per_mtok=Decimal(0))

    cost = price.cost(TokenUsage(prompt_tokens=1_000_000, cached_prompt_tokens=500_000))

    assert cost == Decimal(2)


def test_cached_tokens_beyond_the_prompt_are_not_charged_twice() -> None:
    price = ModelPrice(
        input_per_mtok=Decimal(1), cached_input_per_mtok=Decimal(0), output_per_mtok=Decimal(0)
    )

    cost = price.cost(TokenUsage(prompt_tokens=1_000_000, cached_prompt_tokens=3_000_000))

    assert cost == Decimal(0)


def test_cost_is_exact_for_one_token() -> None:
    price = ModelPrice(input_per_mtok=Decimal("0.33"), output_per_mtok=Decimal("0.71"))

    assert price.cost(TokenUsage(prompt_tokens=1)) == Decimal("0.00000033")


def test_request_needs_at_least_one_message() -> None:
    with pytest.raises(ValidationError):
        LLMRequest[Plan](task=LLMTask.PLAN, messages=(), schema=Plan)


@pytest.mark.parametrize("max_tokens", [0, -5])
def test_request_needs_room_for_a_reply(max_tokens: int) -> None:
    with pytest.raises(ValidationError):
        plan_request(max_tokens=max_tokens)


@pytest.mark.parametrize("temperature", [-0.1, 2.1])
def test_request_temperature_is_between_0_and_2(temperature: float) -> None:
    with pytest.raises(ValidationError):
        LLMRequest[Plan](
            task=LLMTask.PLAN,
            messages=(Message(role="user", content="x"),),
            schema=Plan,
            temperature=temperature,
        )


def test_request_defaults() -> None:
    request = LLMRequest[Plan](
        task=LLMTask.SUMMARIZE, messages=(Message(role="user", content="x"),), schema=Plan
    )

    assert request.schema_ is Plan
    assert request.max_tokens == 2048
    assert request.temperature == pytest.approx(0.2)


def test_message_role_is_limited() -> None:
    with pytest.raises(ValidationError):
        Message(role="tool", content="x")  # type: ignore[arg-type]


def test_response_adds_up_every_attempt() -> None:
    response = LLMResponse[Plan](
        value=PLAN,
        model="b",
        attempts=(
            Attempt(
                model="a",
                outcome="bad_output",
                usage=TokenUsage(prompt_tokens=10),
                cost_usd=Decimal("0.1"),
            ),
            Attempt(
                model="b",
                outcome="ok",
                usage=TokenUsage(completion_tokens=5),
                cost_usd=Decimal("0.2"),
            ),
        ),
    )

    assert response.usage == TokenUsage(prompt_tokens=10, completion_tokens=5)
    assert response.cost_usd == Decimal("0.3")
    assert response.fell_back


def test_response_from_the_first_model_did_not_fall_back() -> None:
    response = LLMResponse[Plan](
        value=PLAN, model="a", attempts=(Attempt(model="a", outcome="ok"),)
    )

    assert not response.fell_back
    assert response.cost_usd == Decimal(0)


def test_response_needs_an_attempt() -> None:
    with pytest.raises(ValidationError):
        LLMResponse[Plan](value=PLAN, model="a", attempts=())


def test_error_carries_what_the_attempts_spent() -> None:
    error = LLMUnavailableError(
        "down",
        (
            Attempt(
                model="a",
                outcome="bad_output",
                usage=TokenUsage(prompt_tokens=7),
                cost_usd=Decimal("0.01"),
            ),
            Attempt(model="a", outcome="rate_limited"),
        ),
    )

    assert isinstance(error, LLMError)
    assert str(error) == "down"
    assert error.usage == TokenUsage(prompt_tokens=7)
    assert error.cost_usd == Decimal("0.01")


def test_error_without_attempts_spent_nothing() -> None:
    error = LLMError("x")

    assert error.attempts == ()
    assert error.usage == TokenUsage()
    assert error.cost_usd == Decimal(0)
