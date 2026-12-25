"""Circuit breakers (ADR-0052): skip what keeps failing, and try it again now and then."""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.circuit_breaker import CircuitBreaker
from incidentpilot.adapters.cognito import CognitoIdentity
from incidentpilot.adapters.groq import GroqLLMClient
from incidentpilot.adapters.groq.catalog import GPT_OSS_20B, GPT_OSS_120B
from incidentpilot.adapters.rate_limit import ModelRateLimiter
from incidentpilot.domain.llm import LLMUnavailableError
from incidentpilot.domain.ports.identity import IdentityError, WrongCredentialsError
from tests.support.llm import FAKE_KEY, FakeGroq, SleepClock, completion, error, plan_request


class Time:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def time() -> Time:
    return Time()


def test_it_opens_after_failures_in_a_row_and_lets_one_trial_through(time: Time) -> None:
    breaker = CircuitBreaker("it", failures=3, open_s=10, monotonic=time)
    breaker.failed()
    breaker.failed()
    breaker.succeeded()  # not in a row any more
    breaker.failed()
    breaker.failed()
    assert breaker.allow()
    breaker.failed()

    assert breaker.is_open
    assert not breaker.allow()
    time.now += 10
    assert [breaker.allow(), breaker.allow()] == [True, False]  # one trial, not a rush


def test_a_failed_trial_keeps_it_open_and_a_good_one_closes_it(time: Time) -> None:
    breaker = CircuitBreaker("it", failures=1, open_s=10, monotonic=time)
    breaker.failed()
    time.now += 10
    assert breaker.allow()
    breaker.failed()
    time.now += 9
    assert not breaker.allow()
    time.now += 1
    assert breaker.allow()
    breaker.succeeded()
    assert not breaker.is_open
    assert breaker.allow()
    assert breaker.allow()


@pytest.mark.parametrize(("failures", "open_s"), [(0, 10), (1, 0)])
def test_a_breaker_that_cannot_work_is_refused(failures: int, open_s: float) -> None:
    with pytest.raises(ValueError, match="breaker"):
        CircuitBreaker("it", failures=failures, open_s=open_s)


async def test_a_model_that_is_down_is_skipped_until_it_answers_again(time: Time) -> None:
    api = FakeGroq()
    api.script[GPT_OSS_120B] = [error(503) for _ in range(5)]
    api.script[GPT_OSS_20B] = [completion() for _ in range(4)]
    async with api.client() as http:
        client = GroqLLMClient(
            http,
            FAKE_KEY,
            limiter=ModelRateLimiter({}),
            sleep=SleepClock().sleep,
            monotonic=time,
        )
        for _ in range(3):
            assert (await client.complete(plan_request())).model == GPT_OSS_20B
        assert api.models_called().count(GPT_OSS_120B) == 5  # 3, then 2, then skipped

        time.now += 30
        api.script[GPT_OSS_120B] = [completion()]
        assert (await client.complete(plan_request())).model == GPT_OSS_120B


async def test_with_every_model_down_the_call_fails_at_once(time: Time) -> None:
    api = FakeGroq()
    for model in (GPT_OSS_120B, GPT_OSS_20B):
        api.script[model] = [error(500) for _ in range(5)]
    async with api.client() as http:
        client = GroqLLMClient(
            http, FAKE_KEY, limiter=ModelRateLimiter({}), sleep=SleepClock().sleep, monotonic=time
        )
        for _ in range(2):
            with pytest.raises(LLMUnavailableError):
                await client.complete(plan_request())
        assert len(api.requests) == 10
        with pytest.raises(LLMUnavailableError):
            await client.complete(plan_request())
        assert len(api.requests) == 10


async def test_sign_in_fails_fast_while_cognito_is_down(time: Time) -> None:
    calls = 0
    status = 503

    def cognito(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"__type": "x#NotAuthorizedException"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(cognito)) as http:
        people = CognitoIdentity(http, "ap-south-1", "client", monotonic=time)

        async def sign_in() -> None:
            await people.sign_in("ada@example.org", SecretStr("not a real one"))

        for _ in range(7):
            with pytest.raises(IdentityError):
                await sign_in()
        assert calls == 5

        time.now += 30
        status = 400  # it answers again: a wrong password is an answer
        for _ in range(7):
            with pytest.raises(WrongCredentialsError):
                await sign_in()
        assert calls == 12
