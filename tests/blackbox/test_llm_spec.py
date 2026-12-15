"""Black-box: the LLM port, from the IP-9 story and ADR-0011.

Techniques:
- Decision table: what the client does with each kind of provider reply (retry the same
  model, fall back to the next, or stop), read from ADR-0011, not from the code.
- Equivalence classes: one task from each routing class (reasoning tasks, summaries).
- Boundary values: the token budget just above, at and just below the requested max_tokens.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.groq import GroqLLMClient
from incidentpilot.adapters.groq.catalog import GPT_OSS_20B, GPT_OSS_120B
from incidentpilot.adapters.rate_limit import ModelRateLimiter
from incidentpilot.domain.budget import Budget, BudgetExceededError, Usage
from incidentpilot.domain.llm import LLMError, LLMRequestError, LLMTask, TokenUsage
from incidentpilot.orchestrator import BudgetedLLMClient, BudgetTracker, RetryPolicy
from tests.support.llm import (
    FAKE_KEY,
    GOOD_PLAN,
    FakeGroq,
    SleepClock,
    completion,
    error,
    plan_request,
)
from tests.support.orchestration import ManualMonotonic

# reply from the primary model -> (models called, in order; error raised or None)
DECISIONS = [
    ("success", [completion()], [GPT_OSS_120B], None),
    (
        "rate limited, short wait",
        [error(429, headers={"retry-after": "1"}), completion()],
        [GPT_OSS_120B] * 2,
        None,
    ),
    (
        "rate limited, long wait",
        [error(429, headers={"retry-after": "999"})],
        [GPT_OSS_120B, GPT_OSS_20B],
        None,
    ),
    ("server error", [error(502), completion()], [GPT_OSS_120B] * 2, None),
    ("timeout", [httpx.ReadTimeout("t"), completion()], [GPT_OSS_120B] * 2, None),
    ("output not matching schema", [completion('{"x": 1}')], [GPT_OSS_120B, GPT_OSS_20B], None),
    (
        "provider schema check failed",
        [error(400, "json_validate_failed")],
        [GPT_OSS_120B, GPT_OSS_20B],
        None,
    ),
    ("model retired", [error(404, "model_decommissioned")], [GPT_OSS_120B, GPT_OSS_20B], None),
    ("bad key", [error(401, "invalid_api_key")], [GPT_OSS_120B], LLMRequestError),
    ("bad request", [error(400, "invalid_request")], [GPT_OSS_120B], LLMRequestError),
]


@pytest.fixture
def api() -> FakeGroq:
    return FakeGroq()


@pytest.fixture
async def client(api: FakeGroq) -> AsyncIterator[GroqLLMClient]:
    async with api.client() as http:
        yield GroqLLMClient(
            http,
            FAKE_KEY,
            limiter=ModelRateLimiter({}),
            retry=RetryPolicy(base_delay_s=0),
            max_retry_wait_s=30,
            sleep=SleepClock().sleep,
        )


@pytest.mark.parametrize(
    ("case", "replies", "models", "raised"), DECISIONS, ids=[d[0] for d in DECISIONS]
)
async def test_decision_table(
    api: FakeGroq,
    client: GroqLLMClient,
    case: str,
    replies: list[object],
    models: list[str],
    raised: type[LLMError] | None,
) -> None:
    api.script[GPT_OSS_120B] = list(replies)  # type: ignore[arg-type]
    api.script[GPT_OSS_20B] = [completion()]

    if raised is None:
        await client.complete(plan_request())
    else:
        with pytest.raises(raised):
            await client.complete(plan_request())

    assert api.models_called() == models, case


@pytest.mark.parametrize(
    ("task", "model"), [(LLMTask.CRITIQUE, GPT_OSS_120B), (LLMTask.SUMMARIZE, GPT_OSS_20B)]
)
async def test_routing_classes(
    api: FakeGroq, client: GroqLLMClient, task: LLMTask, model: str
) -> None:
    api.script[model] = [completion()]

    assert (await client.complete(plan_request(task))).model == model


@pytest.mark.parametrize(("left", "sent"), [(501, 500), (500, 500), (499, 499), (1, 1)])
async def test_max_tokens_boundary(left: int, sent: int) -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD_PLAN]}, usage=TokenUsage())
    budget = BudgetTracker(Budget(max_tokens=1000), Usage(tokens=1000 - left), ManualMonotonic())

    await BudgetedLLMClient(llm, budget).complete(plan_request(max_tokens=500))

    assert llm.requests[0].max_tokens == sent


async def test_no_tokens_left_means_no_call() -> None:
    llm = FakeLLM({LLMTask.PLAN: [GOOD_PLAN]})
    budget = BudgetTracker(Budget(max_tokens=1000), Usage(tokens=1000), ManualMonotonic())

    with pytest.raises(BudgetExceededError):
        await BudgetedLLMClient(llm, budget).complete(plan_request())
    assert llm.requests == []


async def test_cost_is_charged_in_exact_dollars(api: FakeGroq, client: GroqLLMClient) -> None:
    api.script[GPT_OSS_120B] = [completion(prompt_tokens=3, completion_tokens=1)]
    budget = BudgetTracker(Budget(), Usage(), ManualMonotonic())

    await BudgetedLLMClient(client, budget).complete(plan_request())

    assert budget.usage().cost_usd == Decimal("0.0000017")  # 3 * 0.33 + 1 * 0.71, per million
