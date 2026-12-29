"""Caching decorators for tools and the model (IP-27, ADR-0034).

``CachingTools`` and ``CachingLLMClient`` wrap a ToolPort and an LLMClient and answer a repeated
request from a ``Cache`` (Decorator pattern), so a repeated tool call or model call costs
nothing. Keys are the SHA-256 of a canonical JSON of everything that decides the answer:

- a tool call: the tool's name and every argument. A tool result is only cached when its
  arguments carry the incident's time window (``start``/``end`` or ``since``), or the tool is
  timeless (a commit's diff, a runbook search), so a run never reuses a result from another
  incident's window.
- a model call: a namespace (the models the route may use), the task, the prompt version, every
  message, the reply schema, the temperature and the token limit.

A hit is a ``hit`` on the current span and adds one to ``<layer>_hit``; a miss adds to
``<layer>_miss``. A cached model reply is returned with zero usage and cost, so the run's
budget is not charged for it. Failures are never cached, and a cache that fails is skipped.

Steps run side by side, so two can ask the same at the same moment. The second then waits for the
first and takes its answer from the cache (``Asking``) instead of paying for it again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from opentelemetry import trace
from pydantic import BaseModel, JsonValue, ValidationError

from incidentpilot.domain.llm import Attempt, LLMRequest, LLMResponse
from incidentpilot.domain.ports.cache import Cache
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.tool_port import ToolPort
from incidentpilot.domain.tools import ToolResult, ToolSpec

logger = logging.getLogger(__name__)

WINDOW_ARGUMENTS = frozenset({"start", "end", "since"})
"""Arguments that pin a tool call to a time window."""

TIMELESS_TOOLS = frozenset({"show_diff", "search_runbooks"})
"""Tools whose answer does not depend on when the incident happened."""

TOOL_LAYER = "tool"
LLM_LAYER = "llm"


def cache_key(kind: str, payload: Any) -> str:
    """``<kind>:`` and the SHA-256 of ``payload`` as canonical JSON (sorted keys, no spaces)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return f"{kind}:{hashlib.sha256(canonical.encode()).hexdigest()}"


def cacheable_tool_call(tool: str, arguments: Mapping[str, JsonValue]) -> bool:
    """Whether a result may be reused: pinned to a window, or timeless."""
    return tool in TIMELESS_TOOLS or bool(WINDOW_ARGUMENTS.intersection(arguments))


async def _record(cache: Cache, layer: str, hit: bool) -> None:
    trace.get_current_span().set_attribute(f"incidentpilot.cache.{layer}", "hit" if hit else "miss")
    try:
        await cache.count(f"{layer}_{'hit' if hit else 'miss'}")
    except Exception:
        logger.warning("cache counter failed", exc_info=True)


async def _get(cache: Cache, key: str) -> str | None:
    try:
        return await cache.get(key)
    except Exception:
        logger.warning("cache read failed; calling through", exc_info=True)
        return None


async def _put(cache: Cache, key: str, value: str, ttl_s: float) -> None:
    try:
        await cache.put(key, value, ttl_s)
    except Exception:
        logger.warning("cache write failed", exc_info=True)


class Asking:
    """Which keys are being worked out right now, in this process."""

    def __init__(self) -> None:
        self._keys: dict[str, asyncio.Event] = {}

    async def another(self, key: str) -> bool:
        """False when nobody is working on the key. Otherwise True, once they are done."""
        done = self._keys.get(key)
        if done is None:
            return False
        await done.wait()
        return True

    @asynccontextmanager
    async def first(self, key: str) -> AsyncIterator[None]:
        """Others who ask for the key wait until this ends, however it ends. After a failure they
        all ask for themselves at once, as they would without this."""
        done = self._keys.setdefault(key, asyncio.Event())
        try:
            yield
        finally:
            if self._keys.get(key) is done:
                del self._keys[key]
            done.set()


class CachingTools:
    """A ToolPort that answers repeated, window-pinned calls from the cache."""

    def __init__(self, inner: ToolPort, cache: Cache, ttl_s: float) -> None:
        self._inner = inner
        self._cache = cache
        self._ttl_s = ttl_s
        self._asking = Asking()

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return await self._inner.list_tools()

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        if not cacheable_tool_call(tool, arguments):
            return await self._inner.call(tool, arguments)
        key = cache_key(TOOL_LAYER, {"tool": tool, "arguments": dict(arguments)})
        held = await self._held(key, tool)
        if held is None and await self._asking.another(key):
            held = await self._held(key, tool)
        if held is not None:
            await _record(self._cache, TOOL_LAYER, hit=True)
            return held
        async with self._asking.first(key):  # no await before this, or two could be first
            await _record(self._cache, TOOL_LAYER, hit=False)
            result = await self._inner.call(tool, arguments)
            await _put(self._cache, key, result.model_dump_json(), self._ttl_s)
        return result

    async def _held(self, key: str, tool: str) -> ToolResult | None:
        cached = await _get(self._cache, key)
        if cached is None:
            return None
        try:
            return ToolResult.model_validate_json(cached)
        except ValidationError:
            logger.warning("unreadable cached result for %s; calling through", tool)
            return None


class CachingLLMClient:
    """An LLMClient that answers a repeated request from the cache, free of charge."""

    def __init__(self, inner: LLMClient, cache: Cache, ttl_s: float, namespace: str = "") -> None:
        self._inner = inner
        self._cache = cache
        self._ttl_s = ttl_s
        self._namespace = namespace
        self._asking = Asking()

    def key(self, request: LLMRequest[Any]) -> str:
        schema = request.schema_
        return cache_key(
            LLM_LAYER,
            {
                "namespace": self._namespace,
                "task": request.task.value,
                "prompt": request.prompt,
                "messages": [[m.role, m.content] for m in request.messages],
                "schema": f"{schema.__module__}.{schema.__qualname__}",
                "schema_json": schema.model_json_schema(),
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
            },
        )

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        key = self.key(request)
        held = await self._held(key, request)
        if held is None and await self._asking.another(key):
            held = await self._held(key, request)
        if held is not None:
            await _record(self._cache, LLM_LAYER, hit=True)
            return held
        async with self._asking.first(key):  # no await before this, or two could be first
            await _record(self._cache, LLM_LAYER, hit=False)
            response = await self._inner.complete(request)
            payload = {"model": response.model, "value": response.value.model_dump(mode="json")}
            await _put(self._cache, key, json.dumps(payload), self._ttl_s)
        return response

    async def _held[T: BaseModel](self, key: str, request: LLMRequest[T]) -> LLMResponse[T] | None:
        cached = await _get(self._cache, key)
        if cached is None:
            return None
        try:
            stored = json.loads(cached)
            value = request.schema_.model_validate(stored["value"])
            model = str(stored["model"])
        except (ValueError, KeyError, TypeError, ValidationError):
            logger.warning("unreadable cached reply for %s; calling through", request.task)
            return None
        return LLMResponse[T](
            value=value, model=model, attempts=(Attempt(model=model, outcome="ok"),)
        )


def prometheus_text(counters: Mapping[str, int]) -> str:
    """The cache counters in Prometheus' text format, one series per layer and result."""
    lines = [
        "# HELP incidentpilot_cache_requests_total Cache lookups by layer and result (IP-27).",
        "# TYPE incidentpilot_cache_requests_total counter",
    ]
    for layer in (TOOL_LAYER, LLM_LAYER):
        for result in ("hit", "miss"):
            value = counters.get(f"{layer}_{result}", 0)
            lines.append(
                f'incidentpilot_cache_requests_total{{layer="{layer}",result="{result}"}} {value}'
            )
    return "\n".join(lines) + "\n"
