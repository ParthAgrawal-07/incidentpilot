"""Caching of tool results and model replies (IP-27, ADR-0034)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, JsonValue

from incidentpilot.adapters.cache import InMemoryCache
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.config import Optimization, Settings
from incidentpilot.domain.llm import (
    LLMRequest,
    LLMResponse,
    LLMTask,
    LLMUnavailableError,
    Message,
    TokenUsage,
)
from incidentpilot.domain.tools import ToolItem, ToolResult, ToolSpec
from incidentpilot.orchestrator.caching import (
    CachingLLMClient,
    CachingTools,
    cache_key,
    cacheable_tool_call,
    prometheus_text,
)
from tests.support.tools import FakeTools

T0 = datetime(2027, 1, 25, 9, 0, tzinfo=UTC)
WINDOW: dict[str, JsonValue] = {
    "logql": '{service="payments"}',
    "start": "2027-01-25T08:45:00+00:00",
    "end": "2027-01-25T09:10:00+00:00",
}
LOGS = ToolResult(
    tool="search_logs",
    source="loki",
    query="q",
    items=(ToolItem(citation_id="log:1", observed_at=T0, summary="ERROR x"),),
)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Reply(BaseModel):
    answer: str


def request(content: str = "why?", temperature: float = 0.0) -> LLMRequest[Reply]:
    return LLMRequest(
        task=LLMTask.SUMMARIZE,
        messages=(Message(role="user", content=content),),
        schema=Reply,
        temperature=temperature,
        prompt="logs/v2",
    )


class BrokenCache(InMemoryCache):
    async def get(self, key: str) -> str | None:
        raise ConnectionError("redis is down")

    async def put(self, key: str, value: str, ttl_s: float) -> None:
        raise ConnectionError("redis is down")

    async def count(self, name: str) -> None:
        raise ConnectionError("redis is down")


# ---------- keys ----------


def test_keys_ignore_argument_order_and_differ_by_kind() -> None:
    assert cache_key("tool", {"a": 1, "b": 2}) == cache_key("tool", {"b": 2, "a": 1})
    assert cache_key("tool", {"a": 1}) != cache_key("llm", {"a": 1})
    assert cache_key("tool", {"a": 1}).startswith("tool:")
    assert len(cache_key("tool", {"a": 1})) == len("tool:") + 64


@pytest.mark.parametrize(
    ("tool", "arguments", "cacheable"),
    [
        ("search_logs", WINDOW, True),
        ("recent_commits", {"service": "payments", "since": "2027-01-18"}, True),
        ("show_diff", {"commit": "abc"}, True),
        ("search_runbooks", {"query": "5xx"}, True),
        ("query_metrics", {"promql": "up"}, False),  # no window: could be any incident's
    ],
)
def test_only_window_pinned_or_timeless_calls_are_cached(
    tool: str, arguments: dict[str, JsonValue], cacheable: bool
) -> None:
    assert cacheable_tool_call(tool, arguments) is cacheable


# ---------- tools ----------


async def test_a_repeated_tool_call_is_a_hit() -> None:
    inner, cache = FakeTools({"search_logs": LOGS}), InMemoryCache()
    tools = CachingTools(inner, cache, ttl_s=60)

    first = await tools.call("search_logs", WINDOW)
    second = await tools.call("search_logs", dict(reversed(list(WINDOW.items()))))

    assert first == second == LOGS
    assert len(inner.calls) == 1
    assert await cache.counters() == {"tool_miss": 1, "tool_hit": 1}


async def test_another_incident_window_is_a_miss() -> None:
    inner, cache = FakeTools({"search_logs": LOGS}), InMemoryCache()
    tools = CachingTools(inner, cache, ttl_s=60)

    await tools.call("search_logs", WINDOW)
    await tools.call("search_logs", {**WINDOW, "end": "2027-01-25T09:11:00+00:00"})

    assert len(inner.calls) == 2
    assert await cache.counters() == {"tool_miss": 2}


async def test_an_expired_result_is_a_miss() -> None:
    clock = Clock()
    inner, cache = FakeTools({"search_logs": LOGS}), InMemoryCache(monotonic=clock)
    tools = CachingTools(inner, cache, ttl_s=60)

    await tools.call("search_logs", WINDOW)
    clock.now += 59.9
    await tools.call("search_logs", WINDOW)
    clock.now += 0.1
    await tools.call("search_logs", WINDOW)

    assert len(inner.calls) == 2


async def test_unpinned_calls_and_failures_are_never_cached() -> None:
    inner, cache = FakeTools({"query_metrics": LOGS}), InMemoryCache()
    tools = CachingTools(inner, cache, ttl_s=60)
    await tools.call("query_metrics", {"promql": "up"})
    await tools.call("query_metrics", {"promql": "up"})
    assert len(inner.calls) == 2
    assert await cache.counters() == {}

    with pytest.raises(Exception, match="not scripted"):
        await tools.call("show_diff", {"commit": "abc"})
    assert await cache.counters() == {"tool_miss": 1}
    assert await tools.list_tools() == await inner.list_tools()


async def test_a_corrupt_entry_or_a_broken_cache_calls_through() -> None:
    inner, cache = FakeTools({"search_logs": LOGS}), InMemoryCache()
    tools = CachingTools(inner, cache, ttl_s=60)
    await cache.put(cache_key("tool", {"tool": "search_logs", "arguments": WINDOW}), "{", 60)
    assert await tools.call("search_logs", WINDOW) == LOGS

    broken = CachingTools(inner, BrokenCache(), ttl_s=60)
    assert await broken.call("search_logs", WINDOW) == LOGS
    assert len(inner.calls) == 2


# ---------- model ----------


async def test_a_repeated_model_call_is_free() -> None:
    usage = TokenUsage(prompt_tokens=900, completion_tokens=100)
    inner = FakeLLM({LLMTask.SUMMARIZE: [{"answer": "pool"}]}, usage=usage)
    cache = InMemoryCache()
    llm = CachingLLMClient(inner, cache, ttl_s=60, namespace="m1")

    first = await llm.complete(request())
    second = await llm.complete(request())

    assert first.value == second.value == Reply(answer="pool")
    assert first.usage.total_tokens == 1000
    assert second.usage.total_tokens == 0
    assert second.cost_usd == Decimal(0)
    assert second.model == "fake"
    assert len(inner.requests) == 1
    assert await cache.counters() == {"llm_miss": 1, "llm_hit": 1}


@pytest.mark.parametrize(
    "other",
    [
        lambda: request(content="why now?"),
        lambda: request(temperature=0.5),
        lambda: request().model_copy(update={"prompt": "logs/v3"}),
        lambda: request().model_copy(update={"task": LLMTask.CRITIQUE}),
        lambda: request().model_copy(update={"max_tokens": 10}),
    ],
)
async def test_any_change_to_the_request_is_a_miss(other: Any) -> None:
    llm = CachingLLMClient(FakeLLM(responder=lambda r: {"answer": "x"}), InMemoryCache(), 60)
    assert llm.key(request()) != llm.key(other())


async def test_another_namespace_is_a_miss() -> None:
    cache = InMemoryCache()
    a = CachingLLMClient(FakeLLM(), cache, 60, namespace="models-a")
    b = CachingLLMClient(FakeLLM(), cache, 60, namespace="models-b")
    assert a.key(request()) != b.key(request())


async def test_a_failed_model_call_is_not_cached() -> None:
    inner = FakeLLM({LLMTask.SUMMARIZE: [LLMUnavailableError("down"), {"answer": "ok"}]})
    cache = InMemoryCache()
    llm = CachingLLMClient(inner, cache, ttl_s=60)

    with pytest.raises(LLMUnavailableError):
        await llm.complete(request())
    assert (await llm.complete(request())).value.answer == "ok"
    assert len(inner.requests) == 2


async def test_a_corrupt_reply_or_a_broken_cache_calls_through() -> None:
    inner = FakeLLM(responder=lambda r: {"answer": "fresh"})
    cache = InMemoryCache()
    llm = CachingLLMClient(inner, cache, ttl_s=60)
    for bad in ("{", json.dumps({"model": "m"}), json.dumps({"model": "m", "value": {}})):
        await cache.put(llm.key(request()), bad, 60)
        assert (await llm.complete(request())).value.answer == "fresh"

    broken = CachingLLMClient(inner, BrokenCache(), ttl_s=60)
    assert (await broken.complete(request())).value.answer == "fresh"


# ---------- the in-memory store ----------


async def test_a_full_cache_drops_expired_entries_then_the_one_expiring_first() -> None:
    clock = Clock()
    cache = InMemoryCache(max_entries=2, monotonic=clock)
    await cache.put("a", "1", 10)
    await cache.put("b", "2", 50)
    clock.now += 20  # a has expired
    await cache.put("c", "3", 50)
    assert (await cache.get("b"), await cache.get("c")) == ("2", "3")
    await cache.put("d", "4", 100)  # nothing expired: b goes, it expires first
    assert await cache.get("b") is None
    assert (await cache.get("c"), await cache.get("d")) == ("3", "4")
    await cache.put("d", "5", 100)  # replacing a key never evicts
    assert (await cache.get("c"), await cache.get("d")) == ("3", "5")


async def test_a_zero_ttl_stores_nothing_and_size_must_be_positive() -> None:
    cache = InMemoryCache()
    await cache.put("a", "1", 0)
    assert await cache.get("a") is None
    with pytest.raises(ValueError, match="at least 1"):
        InMemoryCache(max_entries=0)


# ---------- metrics and settings ----------


def test_counters_are_exported_in_prometheus_text() -> None:
    text = prometheus_text({"tool_hit": 3, "llm_miss": 2})
    assert 'incidentpilot_cache_requests_total{layer="tool",result="hit"} 3' in text
    assert 'incidentpilot_cache_requests_total{layer="tool",result="miss"} 0' in text
    assert 'incidentpilot_cache_requests_total{layer="llm",result="miss"} 2' in text
    assert text.startswith("# HELP")


def test_the_cache_is_built_only_in_v2() -> None:
    from incidentpilot.bootstrap import cached_llm, cached_tools, run_cache

    v1 = Settings()
    v2 = Settings(optimizations=frozenset({Optimization.CACHE}))
    assert run_cache(v1) is None
    assert isinstance(run_cache(v2), InMemoryCache)
    llm, tools = FakeLLM(), FakeTools()
    assert cached_llm(llm, v1, None) is llm
    assert cached_tools(tools, v1, None) is tools
    assert isinstance(cached_llm(llm, v2, InMemoryCache()), CachingLLMClient)
    assert isinstance(cached_tools(tools, v2, InMemoryCache()), CachingTools)


async def test_the_same_question_asked_at_once_is_paid_for_once() -> None:
    cache, go = InMemoryCache(), asyncio.Event()
    asked: list[object] = []

    class Slow(FakeLLM):
        async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
            asked.append(request)
            await go.wait()
            return await super().complete(request)

    llm = CachingLLMClient(Slow(responder=lambda r: {"answer": "x"}), cache, 60)
    calls = [asyncio.create_task(llm.complete(request())) for _ in range(4)]
    other = asyncio.create_task(llm.complete(request("something else")))
    await asyncio.sleep(0.01)
    go.set()
    first, *rest = await asyncio.gather(*calls)
    await other
    assert len(asked) == 2
    assert {reply.value.answer for reply in (first, *rest)} == {"x"}
    assert sum(a.cost_usd for reply in rest for a in reply.attempts) == 0
    assert await cache.counters() == {"llm_miss": 2, "llm_hit": 3}


@pytest.mark.parametrize("cancelled", [False, True])
async def test_when_the_first_call_fails_the_others_ask_for_themselves(cancelled: bool) -> None:
    calls = 0
    started = asyncio.Event()

    class Flaky:
        async def list_tools(self) -> tuple[ToolSpec, ...]:
            return ()

        async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await asyncio.sleep(3600 if cancelled else 0.01)
                raise RuntimeError
            return LOGS

    tools = CachingTools(Flaky(), InMemoryCache(), 60)
    first = asyncio.create_task(tools.call("search_logs", WINDOW))
    await started.wait()
    others = [asyncio.create_task(tools.call("search_logs", WINDOW)) for _ in range(2)]
    await asyncio.sleep(0)
    if cancelled:
        first.cancel()
    with pytest.raises(asyncio.CancelledError if cancelled else RuntimeError):
        await first
    async with asyncio.timeout(1):
        assert len(await asyncio.gather(*others)) == 2
        await tools.call("search_logs", WINDOW)
    assert calls in (2, 3)  # nobody waits any more, and the next one finds the answer
