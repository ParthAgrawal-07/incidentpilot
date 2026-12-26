"""LLMClient for Groq's OpenAI-compatible chat completions API.

For each request: pick the route for the task, then for each model on it (primary first)
make up to ``attempts_per_model`` calls. Between calls it waits on a client-side rate
limiter, honours ``retry-after`` on HTTP 429, and backs off with full jitter on timeouts and
5xx. A reply that is not valid JSON for the requested schema, a model Groq has retired, or a
wait longer than ``max_retry_wait_s`` moves on to the next model. A model that did not answer
five times in a row is skipped for 30 s (its circuit breaker, ADR-0052). Errors that another try
cannot fix (bad key, bad parameters) raise LLMRequestError at once.

Every attempt is recorded with its tokens and cost, so the budget is charged for failed
attempts too. The API key is only ever placed in the Authorization header; it is never
logged or put in an error.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random as _random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from incidentpilot.adapters.circuit_breaker import CircuitBreaker
from incidentpilot.adapters.groq.catalog import DEFAULT_CATALOG, GroqCatalog, ModelSpec
from incidentpilot.adapters.rate_limit import ModelRateLimiter
from incidentpilot.domain.llm import (
    Attempt,
    LLMRequest,
    LLMRequestError,
    LLMResponse,
    LLMUnavailableError,
    TokenUsage,
)
from incidentpilot.orchestrator.retry import RetryPolicy

log = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
CHARS_PER_TOKEN = 4
"""Rough prompt size estimate for the token bucket; the real count comes back in ``usage``."""

RETIRED_MODEL_CODES = frozenset({"model_decommissioned", "model_not_found"})
BAD_OUTPUT_CODES = frozenset({"json_validate_failed", "tool_use_failed"})


@dataclass(frozen=True)
class _Outcome:
    """What one HTTP call came to."""

    attempt: Attempt
    value: BaseModel | None = None
    retry_same_model: bool = False
    no_answer: bool = False
    """A timeout, a dropped connection or a 5xx: what the model's circuit breaker counts."""
    wait_s: float | None = None
    """Server-requested wait (retry-after), if any."""


class GroqLLMClient:
    """Structured-output LLM calls with routing, fallback, retries and rate limiting."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        api_key: SecretStr,
        *,
        catalog: GroqCatalog = DEFAULT_CATALOG,
        limiter: ModelRateLimiter | None = None,
        retry: RetryPolicy | None = None,
        attempts_per_model: int = 3,
        max_retry_wait_s: float = 30.0,
        base_url: str = GROQ_BASE_URL,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random: Callable[[], float] = _random.random,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key.get_secret_value():
            msg = "the Groq API key is empty"
            raise ValueError(msg)
        if attempts_per_model < 1:
            msg = "each model needs at least 1 attempt"
            raise ValueError(msg)
        if max_retry_wait_s < 0:
            msg = "the longest wait cannot be negative"
            raise ValueError(msg)
        self._http = http
        self._api_key = api_key
        self.catalog = catalog
        self._limiter = limiter or ModelRateLimiter(catalog.limits(), sleep=sleep)
        self._retry = retry or RetryPolicy(base_delay_s=1.0, multiplier=2.0, max_delay_s=20.0)
        self._attempts_per_model = attempts_per_model
        self._max_retry_wait_s = max_retry_wait_s
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._sleep = sleep
        self._random = random
        self._breakers = {
            name: CircuitBreaker(name, monotonic=monotonic) for name in catalog.models
        }

    def __repr__(self) -> str:
        return f"GroqLLMClient(url={self._url!r}, models={sorted(self.catalog.models)!r})"

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        attempts: list[Attempt] = []
        for spec in self.catalog.route(request.task):
            breaker = self._breakers[spec.name]
            for number in range(1, self._attempts_per_model + 1):
                if not breaker.allow():
                    break
                await self._limiter.acquire(spec.name, _estimate_tokens(request, spec))
                outcome = await self._call(spec, request)
                attempts.append(outcome.attempt)
                if outcome.no_answer:
                    breaker.failed()
                else:
                    breaker.succeeded()
                if outcome.value is not None:
                    return LLMResponse[T](
                        value=outcome.value,  # type: ignore[arg-type]  # validated as T
                        model=spec.name,
                        attempts=tuple(attempts),
                    )
                if outcome.attempt.outcome == "rejected":
                    msg = f"Groq rejected the {request.task} request to {spec.name}"
                    raise LLMRequestError(msg, tuple(attempts))
                if not outcome.retry_same_model:
                    break
                if number < self._attempts_per_model:
                    delay = self._delay(outcome, number)
                    if delay > self._max_retry_wait_s:
                        log.warning(
                            "%s asks us to wait %.0f s; trying the next model", spec.name, delay
                        )
                        break
                    await self._sleep(delay)
            log.warning("giving up on %s for %s; trying the next model", spec.name, request.task)
        msg = f"no model on the {request.task} route gave a usable reply"
        raise LLMUnavailableError(msg, tuple(attempts))

    def _delay(self, outcome: _Outcome, failed_attempt: int) -> float:
        if outcome.wait_s is not None:
            return outcome.wait_s
        return self._retry.delay(failed_attempt, self._random)

    async def _call(self, spec: ModelSpec, request: LLMRequest[Any]) -> _Outcome:
        try:
            response = await self._http.post(
                self._url,
                json=_payload(spec, request, self.catalog),
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
            )
        except httpx.TimeoutException:
            log.warning("%s timed out", spec.name)
            return _no_answer(spec)
        except httpx.TransportError as exc:
            log.warning("could not reach %s: %s", spec.name, type(exc).__name__)
            return _no_answer(spec)
        return self._interpret(spec, request, response)

    def _interpret(
        self, spec: ModelSpec, request: LLMRequest[Any], response: httpx.Response
    ) -> _Outcome:
        status = response.status_code
        if status == httpx.codes.TOO_MANY_REQUESTS:
            self._limiter.penalise(spec.name)
            wait = _retry_after(response)
            log.warning("%s rate limited us (retry after %s s)", spec.name, wait)
            return _Outcome(
                Attempt(model=spec.name, outcome="rate_limited"),
                retry_same_model=True,
                wait_s=wait,
            )
        if status >= httpx.codes.INTERNAL_SERVER_ERROR:
            log.warning("%s returned HTTP %d", spec.name, status)
            return _no_answer(spec)
        if status != httpx.codes.OK:
            return self._client_error(spec, response)
        return self._parse(spec, request, response)

    def _client_error(self, spec: ModelSpec, response: httpx.Response) -> _Outcome:
        code, message = _error_details(response)
        if code in RETIRED_MODEL_CODES:
            log.warning("%s is not available (%s)", spec.name, code)
            return _Outcome(Attempt(model=spec.name, outcome="unavailable"))
        if code in BAD_OUTPUT_CODES:
            log.warning("%s produced output that failed validation (%s)", spec.name, code)
            return _Outcome(Attempt(model=spec.name, outcome="bad_output"))
        log.error(
            "Groq rejected a request to %s: HTTP %d %s %s",
            spec.name,
            response.status_code,
            code,
            message,
        )
        return _Outcome(Attempt(model=spec.name, outcome="rejected"))

    def _parse(
        self, spec: ModelSpec, request: LLMRequest[Any], response: httpx.Response
    ) -> _Outcome:
        try:
            body = response.json()
            usage = _usage(body.get("usage") or {})
            choice = body["choices"][0]
            content = choice["message"]["content"]
            finish = choice.get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError):
            log.warning("%s returned a body we could not read", spec.name)
            return _Outcome(Attempt(model=spec.name, outcome="bad_output"))
        cost = spec.price.cost(usage)
        if finish == "length":
            log.warning("%s ran out of tokens before finishing the reply", spec.name)
            return _Outcome(_attempt(spec, "bad_output", usage, cost))
        try:
            value = request.schema_.model_validate_json(content or "")
        except ValidationError as exc:
            log.warning(
                "%s reply did not match %s: %d error(s)",
                spec.name,
                request.schema_.__name__,
                exc.error_count(),
            )
            return _Outcome(_attempt(spec, "bad_output", usage, cost))
        return _Outcome(_attempt(spec, "ok", usage, cost), value=value)


def _no_answer(spec: ModelSpec) -> _Outcome:
    attempt = Attempt(model=spec.name, outcome="unavailable")
    return _Outcome(attempt, retry_same_model=True, no_answer=True)


def _attempt(spec: ModelSpec, outcome: Any, usage: TokenUsage, cost: Decimal) -> Attempt:
    return Attempt(model=spec.name, outcome=outcome, usage=usage, cost_usd=cost)


def _payload(spec: ModelSpec, request: LLMRequest[Any], catalog: GroqCatalog) -> dict[str, Any]:
    schema = request.schema_.model_json_schema()
    messages = [m.model_dump() for m in request.messages]
    payload: dict[str, Any] = {
        "model": spec.name,
        "messages": messages,
        "max_completion_tokens": min(request.max_tokens, spec.max_completion_tokens),
        "temperature": request.temperature,
    }
    if spec.output == "json_schema":
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": request.schema_.__name__, "schema": schema, "strict": False},
        }
    else:
        instruction = "Reply with one JSON object only, matching this JSON Schema:\n" + json.dumps(
            schema, separators=(",", ":")
        )
        payload["messages"] = [{"role": "system", "content": instruction}, *messages]
        payload["response_format"] = {"type": "json_object"}
    effort = catalog.effort.get(request.task)
    if spec.reasoning and effort is not None:
        payload["reasoning_effort"] = effort
    return payload


def _estimate_tokens(request: LLMRequest[Any], spec: ModelSpec) -> int:
    chars = sum(len(m.content) for m in request.messages)
    return chars // CHARS_PER_TOKEN + min(request.max_tokens, spec.max_completion_tokens)


def _usage(raw: dict[str, Any]) -> TokenUsage:
    details = raw.get("prompt_tokens_details") or {}
    return TokenUsage(
        prompt_tokens=int(raw.get("prompt_tokens") or 0),
        cached_prompt_tokens=int(details.get("cached_tokens") or 0),
        completion_tokens=int(raw.get("completion_tokens") or 0),
    )


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds from a retry-after header, or None if missing or not a number."""
    raw = response.headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    return max(seconds, 0.0)


def _error_details(response: httpx.Response) -> tuple[str | None, str]:
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        return None, ""
    if not isinstance(error, dict):
        return None, ""
    code = error.get("code")
    return (str(code) if code is not None else None), str(error.get("message") or "")[:200]
