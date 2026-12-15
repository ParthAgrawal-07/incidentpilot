"""White-box tests for the Groq adapter: every branch of reading replies and errors.

Designed from the code: each test names the branch it drives in client.py or catalog.py.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from incidentpilot.adapters.groq import DEFAULT_CATALOG, GroqCatalog, GroqLLMClient, ModelSpec
from incidentpilot.adapters.groq.catalog import GPT_OSS_20B, GPT_OSS_120B
from incidentpilot.adapters.rate_limit import ModelRateLimiter, RateLimits
from incidentpilot.domain.llm import LLMTask, ModelPrice
from incidentpilot.orchestrator import RetryPolicy
from tests.support.llm import FAKE_KEY, FakeGroq, Plan, SleepClock, completion, error, plan_request


@pytest.fixture
def api() -> FakeGroq:
    return FakeGroq()


@pytest.fixture
async def http(api: FakeGroq) -> AsyncIterator[httpx.AsyncClient]:
    async with api.client() as client:
        yield client


def make(http: httpx.AsyncClient, catalog: GroqCatalog = DEFAULT_CATALOG) -> GroqLLMClient:
    clock = SleepClock()
    return GroqLLMClient(
        http,
        FAKE_KEY,
        catalog=catalog,
        limiter=ModelRateLimiter({}),
        retry=RetryPolicy(base_delay_s=0),
        sleep=clock.sleep,
        attempts_per_model=1,
    )


def raw(status: int, body: bytes, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, content=body, headers=headers)


async def first_outcome(api: FakeGroq, http: httpx.AsyncClient, reply: object) -> str:
    """Send one reply to the primary model; return what the client made of it."""
    api.script[GPT_OSS_120B] = [reply]  # type: ignore[list-item]
    api.script[GPT_OSS_20B] = [completion()]
    response = await make(http).complete(plan_request())
    return response.attempts[0].outcome


# _parse: bodies that cannot be read
@pytest.mark.parametrize(
    "body",
    [
        b"not json at all",
        b"{}",  # no choices
        b'{"choices": []}',  # empty choices
        b'{"choices": [{"message": {}}]}',  # no content
        b'{"choices": "nope"}',  # wrong type
    ],
)
async def test_unreadable_success_bodies_count_as_bad_output(
    api: FakeGroq, http: httpx.AsyncClient, body: bytes
) -> None:
    assert await first_outcome(api, http, raw(200, body)) == "bad_output"


async def test_null_content_is_bad_output(api: FakeGroq, http: httpx.AsyncClient) -> None:
    body = {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}
    assert await first_outcome(api, http, httpx.Response(200, json=body)) == "bad_output"


async def test_missing_usage_counts_as_zero_tokens(api: FakeGroq, http: httpx.AsyncClient) -> None:
    body = {
        "choices": [
            {"message": {"content": '{"hypothesis": "x", "steps": []}'}, "finish_reason": "stop"}
        ],
    }
    api.script[GPT_OSS_120B] = [httpx.Response(200, json=body)]

    response = await make(http).complete(plan_request())

    assert response.usage.total_tokens == 0
    assert response.cost_usd == Decimal(0)


async def test_null_cached_token_details_count_as_zero(
    api: FakeGroq, http: httpx.AsyncClient
) -> None:
    response = completion()
    body = response.json()
    body["usage"]["prompt_tokens_details"] = None
    api.script[GPT_OSS_120B] = [httpx.Response(200, json=body)]

    result = await make(http).complete(plan_request())

    assert result.usage.cached_prompt_tokens == 0


# _client_error / _error_details: error bodies of every shape
@pytest.mark.parametrize(
    "reply",
    [
        raw(400, b"<html>bad gateway</html>"),
        raw(400, b"[1, 2]"),  # JSON, but not an object
        httpx.Response(400, json={"error": "just a string"}),
        httpx.Response(400, json={"error": None}),
        httpx.Response(400, json={"error": {"message": "no code"}}),
    ],
)
async def test_odd_error_bodies_are_treated_as_rejections(
    api: FakeGroq, http: httpx.AsyncClient, reply: httpx.Response
) -> None:
    api.script[GPT_OSS_120B] = [reply]

    with pytest.raises(Exception, match=r"^Groq rejected"):
        await make(http).complete(plan_request())


@pytest.mark.parametrize("code", ["model_not_found", "model_decommissioned"])
async def test_missing_models_are_unavailable(
    api: FakeGroq, http: httpx.AsyncClient, code: str
) -> None:
    assert await first_outcome(api, http, error(404, code)) == "unavailable"


async def test_tool_use_failure_is_bad_output(api: FakeGroq, http: httpx.AsyncClient) -> None:
    assert await first_outcome(api, http, error(400, "tool_use_failed")) == "bad_output"


# _retry_after
@pytest.mark.parametrize(("header", "expected"), [("12.5", 12.5), ("-3", 0.0), ("soon", 0.0)])
async def test_retry_after_values(
    api: FakeGroq, http: httpx.AsyncClient, header: str, expected: float
) -> None:
    clock = SleepClock()
    api.script[GPT_OSS_120B] = [error(429, headers={"retry-after": header}), completion()]
    client = GroqLLMClient(
        http,
        FAKE_KEY,
        limiter=ModelRateLimiter({}),
        retry=RetryPolicy(base_delay_s=0),  # a missing or bad header falls back to a 0 s backoff
        sleep=clock.sleep,
    )

    await client.complete(plan_request())

    assert clock.sleeps == [expected]


# _call: transport errors other than timeouts
async def test_connection_errors_are_unavailable(api: FakeGroq, http: httpx.AsyncClient) -> None:
    assert await first_outcome(api, http, httpx.ConnectError("refused")) == "unavailable"


# _payload: models without JSON Schema support, and models without reasoning
async def test_json_object_models_get_the_schema_in_a_system_message(
    api: FakeGroq, http: httpx.AsyncClient
) -> None:
    legacy = ModelSpec(
        name="legacy",
        price=ModelPrice(input_per_mtok=Decimal(1), output_per_mtok=Decimal(1)),
        limits=RateLimits(30, 6000),
        max_completion_tokens=100,
        output="json_object",
    )
    catalog = GroqCatalog(models={"legacy": legacy}, routes=dict.fromkeys(LLMTask, ("legacy",)))
    api.script["legacy"] = [completion()]

    await make(http, catalog).complete(plan_request(max_tokens=500))

    payload = api.payloads()[0]
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["max_completion_tokens"] == 100  # capped at what the model allows
    assert "reasoning_effort" not in payload
    first = payload["messages"][0]
    assert first["role"] == "system"
    assert first["content"].startswith(
        "Reply with one JSON object only, matching this JSON Schema:\n"
    )
    assert json.loads(first["content"].split("\n", 1)[1]) == Plan.model_json_schema()
    assert [m["role"] for m in payload["messages"]] == ["system", "system", "user"]


async def test_tasks_without_an_effort_send_none(api: FakeGroq, http: httpx.AsyncClient) -> None:
    catalog = replace(DEFAULT_CATALOG, effort={})
    api.script[GPT_OSS_120B] = [completion()]

    await make(http, catalog).complete(plan_request())

    assert "reasoning_effort" not in api.payloads()[0]


# catalog.py
def test_catalog_needs_a_route_for_every_task() -> None:
    routes = {LLMTask.PLAN: (GPT_OSS_120B,)}
    with pytest.raises(ValueError, match=r"^no route for task\(s\): critique, fix, summarize$"):
        GroqCatalog(models=DEFAULT_CATALOG.models, routes=routes)


def test_catalog_routes_cannot_be_empty() -> None:
    routes = {**DEFAULT_CATALOG.routes, LLMTask.FIX: ()}
    with pytest.raises(ValueError, match=r"^the route for fix is empty$"):
        GroqCatalog(models=DEFAULT_CATALOG.models, routes=routes)


def test_catalog_routes_only_name_known_models() -> None:
    routes = {**DEFAULT_CATALOG.routes, LLMTask.PLAN: (GPT_OSS_120B, "llama-3.3-70b-versatile")}
    with pytest.raises(
        ValueError, match=r"^the route for plan names unknown model\(s\): llama-3.3-70b-versatile$"
    ):
        GroqCatalog(models=DEFAULT_CATALOG.models, routes=routes)


def test_overrides_replace_only_the_limits_given() -> None:
    catalog = DEFAULT_CATALOG.with_overrides(requests_per_minute=300)

    assert catalog.limits()[GPT_OSS_120B] == RateLimits(300, 8_000)
    assert catalog.models[GPT_OSS_120B].price == DEFAULT_CATALOG.models[GPT_OSS_120B].price
    assert DEFAULT_CATALOG.with_overrides(tokens_per_minute=50_000).limits()[
        GPT_OSS_20B
    ] == RateLimits(10, 50_000)
    assert DEFAULT_CATALOG.with_overrides() == DEFAULT_CATALOG


def test_default_routes_put_the_big_model_first_except_for_summaries() -> None:
    assert [s.name for s in DEFAULT_CATALOG.route(LLMTask.PLAN)] == [GPT_OSS_120B, GPT_OSS_20B]
    assert [s.name for s in DEFAULT_CATALOG.route(LLMTask.SUMMARIZE)] == [GPT_OSS_20B, GPT_OSS_120B]
