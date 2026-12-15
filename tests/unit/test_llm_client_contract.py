"""FakeLLM and the Groq adapter (on a fake Groq API) pass the same LLMClient contract.

The live tests in tests/live check the real Groq API answers the same way.
"""

from collections.abc import AsyncIterator

import httpx
import pytest

from incidentpilot.adapters.fake_llm import FakeLLM, Reply
from incidentpilot.adapters.groq import GroqLLMClient
from incidentpilot.adapters.rate_limit import ModelRateLimiter
from incidentpilot.domain.llm import LLMTask, LLMUnavailableError
from incidentpilot.orchestrator import RetryPolicy
from tests.support.contracts import LLMClientContract, ScriptedLLM
from tests.support.llm import FAKE_KEY, GOOD_PLAN, SleepClock, completion, error


class TestFakeLLM(LLMClientContract):
    @pytest.fixture
    def scripted(self) -> ScriptedLLM:
        def build(outcomes: list[str]) -> FakeLLM:
            replies: list[Reply] = [
                GOOD_PLAN if o == "ok" else LLMUnavailableError("scripted failure")
                for o in outcomes
            ]
            return FakeLLM({LLMTask.PLAN: replies})

        return build


class TestGroqLLMClient(LLMClientContract):
    @pytest.fixture
    async def scripted(self) -> AsyncIterator[ScriptedLLM]:
        clients: list[httpx.AsyncClient] = []

        def build(outcomes: list[str]) -> GroqLLMClient:
            # One attempt per model: "fail" means the primary and the fallback both fail.
            responses: list[httpx.Response] = []
            for outcome in outcomes:
                responses += [completion()] if outcome == "ok" else [error(500), error(503)]

            def handler(_: httpx.Request) -> httpx.Response:
                return responses.pop(0)

            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            clients.append(http)
            return GroqLLMClient(
                http,
                FAKE_KEY,
                limiter=ModelRateLimiter({}),
                retry=RetryPolicy(base_delay_s=0),
                attempts_per_model=1,
                sleep=SleepClock().sleep,
            )

        yield build
        for http in clients:
            await http.aclose()
