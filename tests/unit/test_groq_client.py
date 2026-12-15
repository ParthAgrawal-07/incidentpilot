"""GroqLLMClient against a fake Groq API: routing, retries, fallback, costs, secrecy."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.groq import DEFAULT_CATALOG, GroqLLMClient
from incidentpilot.adapters.groq.catalog import GPT_OSS_20B, GPT_OSS_120B
from incidentpilot.adapters.rate_limit import ModelRateLimiter
from incidentpilot.domain.llm import LLMRequestError, LLMTask, LLMUnavailableError, TokenUsage
from incidentpilot.orchestrator import RetryPolicy
from tests.support.llm import (
    FAKE_KEY,
    GOOD_PLAN,
    FakeGroq,
    Plan,
    SleepClock,
    completion,
    error,
    plan_request,
)


@pytest.fixture
def api() -> FakeGroq:
    return FakeGroq()


@pytest.fixture
def clock() -> SleepClock:
    return SleepClock()


@pytest.fixture
async def http(api: FakeGroq) -> AsyncIterator[httpx.AsyncClient]:
    async with api.client() as client:
        yield client


def make(http: httpx.AsyncClient, clock: SleepClock, **options: object) -> GroqLLMClient:
    defaults: dict[str, object] = {
        "limiter": ModelRateLimiter({}),
        "retry": RetryPolicy(base_delay_s=1, multiplier=2, max_delay_s=8),
        "sleep": clock.sleep,
        "random": lambda: 0.5,
    }
    defaults.update(options)
    return GroqLLMClient(http, FAKE_KEY, **defaults)  # type: ignore[arg-type]


async def test_plan_goes_to_the_big_model_and_comes_back_parsed(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion(prompt_tokens=1000, completion_tokens=500)]

    response = await make(http, clock).complete(plan_request())

    assert response.value == Plan.model_validate(GOOD_PLAN)
    assert response.model == GPT_OSS_120B
    assert not response.fell_back
    assert response.usage == TokenUsage(prompt_tokens=1000, completion_tokens=500)
    assert response.cost_usd == Decimal("0.000685")  # 1000 * 0.33 + 500 * 0.71, per million
    assert clock.sleeps == []


@pytest.mark.parametrize(
    ("task", "model"),
    [
        (LLMTask.PLAN, GPT_OSS_120B),
        (LLMTask.CRITIQUE, GPT_OSS_120B),
        (LLMTask.FIX, GPT_OSS_120B),
        (LLMTask.SUMMARIZE, GPT_OSS_20B),
    ],
)
async def test_each_task_is_routed_to_its_model(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock, task: LLMTask, model: str
) -> None:
    api.script[model] = [completion()]

    response = await make(http, clock).complete(plan_request(task))

    assert response.model == model
    assert api.models_called() == [model]


async def test_the_request_asks_for_json_schema_output_and_sends_the_key(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion()]

    await make(http, clock).complete(plan_request(max_tokens=700))

    request = api.requests[0]
    payload = json.loads(request.content)
    assert request.url == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY.get_secret_value()}"
    assert payload["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Plan", "schema": Plan.model_json_schema(), "strict": False},
    }
    assert payload["max_completion_tokens"] == 700
    assert payload["temperature"] == pytest.approx(0.2)
    assert payload["reasoning_effort"] == "medium"
    assert [m["role"] for m in payload["messages"]] == ["system", "user"]


async def test_summaries_use_low_reasoning_effort(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_20B] = [completion()]

    await make(http, clock).complete(plan_request(LLMTask.SUMMARIZE))

    assert api.payloads()[0]["reasoning_effort"] == "low"


async def test_429_waits_as_long_as_retry_after_says_then_retries(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [
        error(429, "rate_limit_exceeded", headers={"retry-after": "7"}),
        completion(),
    ]

    response = await make(http, clock).complete(plan_request())

    assert clock.sleeps == [7.0]
    assert [a.outcome for a in response.attempts] == ["rate_limited", "ok"]
    assert response.model == GPT_OSS_120B


async def test_429_without_retry_after_backs_off_with_jitter(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [error(429), error(429), completion()]

    await make(http, clock).complete(plan_request())

    assert clock.sleeps == [0.5, 1.0]  # random 0.5 times ceilings of 1 s and 2 s


async def test_server_errors_and_timeouts_are_retried(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [
        error(503),
        httpx.ReadTimeout("slow"),
        completion(),
    ]

    response = await make(http, clock).complete(plan_request())

    assert [a.outcome for a in response.attempts] == ["unavailable", "unavailable", "ok"]


async def test_a_model_that_keeps_failing_falls_back_to_the_next(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [error(500), error(500), error(500)]
    api.script[GPT_OSS_20B] = [completion(model=GPT_OSS_20B)]

    response = await make(http, clock).complete(plan_request())

    assert api.models_called() == [GPT_OSS_120B] * 3 + [GPT_OSS_20B]
    assert response.model == GPT_OSS_20B
    assert response.fell_back
    assert len(clock.sleeps) == 2  # no wait after the last attempt on a model


async def test_a_long_retry_after_moves_to_the_next_model_without_waiting(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [error(429, headers={"retry-after": "3600"})]
    api.script[GPT_OSS_20B] = [completion()]

    response = await make(http, clock, max_retry_wait_s=30).complete(plan_request())

    assert clock.sleeps == []
    assert response.model == GPT_OSS_20B


async def test_output_that_does_not_fit_the_schema_falls_back_and_is_still_charged(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion('{"hypothesis": 3}', prompt_tokens=200)]
    api.script[GPT_OSS_20B] = [completion(prompt_tokens=100)]

    response = await make(http, clock).complete(plan_request())

    assert [a.outcome for a in response.attempts] == ["bad_output", "ok"]
    assert response.usage.prompt_tokens == 300
    assert response.attempts[0].cost_usd > 0


async def test_groq_schema_validation_failure_falls_back(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [error(400, "json_validate_failed")]
    api.script[GPT_OSS_20B] = [completion()]

    response = await make(http, clock).complete(plan_request())

    assert [a.outcome for a in response.attempts] == ["bad_output", "ok"]


async def test_a_retired_model_falls_back(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [error(400, "model_decommissioned")]
    api.script[GPT_OSS_20B] = [completion()]

    response = await make(http, clock).complete(plan_request())

    assert response.model == GPT_OSS_20B
    assert response.attempts[0].outcome == "unavailable"


async def test_a_truncated_reply_falls_back(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion('{"hypo', finish_reason="length")]
    api.script[GPT_OSS_20B] = [completion()]

    response = await make(http, clock).complete(plan_request())

    assert response.attempts[0].outcome == "bad_output"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422])
async def test_a_rejected_request_is_not_retried(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock, status: int
) -> None:
    api.script[GPT_OSS_120B] = [error(status, "invalid_api_key")]

    with pytest.raises(
        LLMRequestError, match=r"^Groq rejected the plan request to openai/gpt-oss-120b$"
    ) as caught:
        await make(http, clock).complete(plan_request())

    assert len(api.requests) == 1
    assert [a.outcome for a in caught.value.attempts] == ["rejected"]


async def test_when_every_model_fails_the_error_lists_every_attempt(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion("not json", prompt_tokens=50)]
    api.script[GPT_OSS_20B] = [error(500)] * 3

    with pytest.raises(
        LLMUnavailableError, match=r"^no model on the plan route gave a usable reply$"
    ) as caught:
        await make(http, clock).complete(plan_request())

    assert [a.model for a in caught.value.attempts] == [GPT_OSS_120B] + [GPT_OSS_20B] * 3
    assert caught.value.usage.prompt_tokens == 50


async def test_cached_prompt_tokens_are_priced_lower(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [
        completion(prompt_tokens=1000, cached_tokens=1000, completion_tokens=0)
    ]

    response = await make(http, clock).complete(plan_request())

    assert response.cost_usd == Decimal("0.00017")


async def test_calls_wait_for_the_rate_limiter(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion(), completion()]
    limiter = ModelRateLimiter(
        DEFAULT_CATALOG.limits(), monotonic=clock.monotonic, sleep=clock.sleep
    )
    client = make(http, clock, limiter=limiter)

    await client.complete(plan_request(max_tokens=10))
    assert clock.sleeps == []
    for _ in range(9):
        await limiter.acquire(GPT_OSS_120B, 1)
    await client.complete(plan_request(max_tokens=10))

    assert clock.sleeps == [pytest.approx(6.0)]  # 10 requests a minute: one every 6 s


async def test_a_429_drains_the_limiter_for_that_model(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [error(429, headers={"retry-after": "0"}), completion()]
    limiter = ModelRateLimiter(
        DEFAULT_CATALOG.limits(), monotonic=clock.monotonic, sleep=clock.sleep
    )

    await make(http, clock, limiter=limiter).complete(plan_request(max_tokens=10))

    assert clock.sleeps[0] == 0.0  # retry-after
    assert clock.sleeps[1] == pytest.approx(6.0)  # then the drained request bucket


async def test_the_key_never_reaches_logs_or_repr(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api.script[GPT_OSS_120B] = [error(429), error(500), error(401, "invalid_api_key")]
    client = make(http, clock)

    with pytest.raises(LLMRequestError) as caught:
        await client.complete(plan_request())

    secret = FAKE_KEY.get_secret_value()
    assert secret not in caplog.text
    assert secret not in repr(client)
    assert secret not in str(caught.value)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"attempts_per_model": 0}, r"^each model needs at least 1 attempt$"),
        ({"max_retry_wait_s": -1}, r"^the longest wait cannot be negative$"),
    ],
)
def test_invalid_options_are_refused(options: dict[str, float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        GroqLLMClient(httpx.AsyncClient(), FAKE_KEY, **options)  # type: ignore[arg-type]


def test_an_empty_key_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^the Groq API key is empty$"):
        GroqLLMClient(httpx.AsyncClient(), SecretStr(""))


def test_defaults() -> None:
    client = GroqLLMClient(httpx.AsyncClient(), FAKE_KEY)

    assert client.catalog is DEFAULT_CATALOG
    assert repr(client) == (
        "GroqLLMClient(url='https://api.groq.com/openai/v1/chat/completions', "
        "models=['openai/gpt-oss-120b', 'openai/gpt-oss-20b'])"
    )


async def test_a_custom_base_url_is_used(
    api: FakeGroq, http: httpx.AsyncClient, clock: SleepClock
) -> None:
    api.script[GPT_OSS_120B] = [completion()]

    await make(http, clock, base_url="https://proxy.example/v1/").complete(plan_request())

    assert str(api.requests[0].url) == "https://proxy.example/v1/chat/completions"
