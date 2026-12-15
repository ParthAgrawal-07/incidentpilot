"""Helpers for LLM tests: a schema, requests, a fake clock that sleeps, and a fake Groq API."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel, SecretStr

from incidentpilot.domain.llm import LLMRequest, LLMTask, Message

FAKE_KEY = SecretStr("gsk_test_not_a_real_key_0123456789")


class Plan(BaseModel):
    """A small structured-output schema used across the LLM tests."""

    hypothesis: str
    steps: list[str]


GOOD_PLAN = {"hypothesis": "bad deploy", "steps": ["roll back", "check errors"]}


def plan_request(task: LLMTask = LLMTask.PLAN, *, max_tokens: int = 500) -> LLMRequest[Plan]:
    return LLMRequest[Plan](
        task=task,
        messages=(
            Message(role="system", content="You are an SRE."),
            Message(role="user", content="Errors jumped after the 14:02 deploy."),
        ),
        schema=Plan,
        max_tokens=max_tokens,
    )


class SleepClock:
    """A monotonic clock whose sleep moves time forward instead of waiting."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def completion(
    content: str | None = None,
    *,
    prompt_tokens: int = 120,
    completion_tokens: int = 40,
    cached_tokens: int | None = None,
    finish_reason: str = "stop",
    model: str = "openai/gpt-oss-120b",
) -> httpx.Response:
    """A Groq chat completion response."""
    usage: dict[str, Any] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
    if cached_tokens is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached_tokens}
    body = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content or json.dumps(GOOD_PLAN)},
                "finish_reason": finish_reason,
            }
        ],
        "usage": usage,
    }
    return httpx.Response(200, json=body)


def error(
    status: int, code: str | None = None, *, headers: dict[str, str] | None = None
) -> httpx.Response:
    body = {
        "error": {"message": f"test error {code}", "type": "invalid_request_error", "code": code}
    }
    return httpx.Response(status, json=body, headers=headers)


Reply = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


@dataclass
class FakeGroq:
    """Answers chat completion calls from a script, per model, and records every request.

    ``script[model]`` is a list of replies used in order; a reply may be a response, an
    exception to raise (e.g. httpx.ReadTimeout) or a function of the request.
    """

    script: dict[str, list[Reply]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        model = json.loads(request.content)["model"]
        replies = self.script.get(model) or []
        if not replies:
            return error(500, "no_script")
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply) and not isinstance(reply, httpx.Response):
            return reply(request)
        return reply

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    def models_called(self) -> list[str]:
        return [p["model"] for p in self.payloads()]
