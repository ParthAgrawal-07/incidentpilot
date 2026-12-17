"""Llama Prompt Guard 2 on Groq, as the guardrails' InjectionClassifier (IP-17, ADR-0018).

Prompt Guard 2 is a small classifier (86M or 22M parameters, 512-token context) that scores
whether a text is a prompt injection or jailbreak. Groq serves it on the chat completions
endpoint. Groq's documentation does not pin down the reply's wording, so the reply is read
defensively: a number from 0 to 1 is the score, a label such as BENIGN or MALICIOUS maps to 0
or 1, and anything else is an error, which the guardrail treats as "check unavailable".

Scores are cached by text, so the same log line repeated across a run is scored once, and
calls are limited to a few at a time. The API key is never logged or put in an error.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict

import httpx
from pydantic import SecretStr

from incidentpilot.adapters.groq.client import GROQ_BASE_URL
from incidentpilot.domain.guardrails import InjectionClassifierError

log = logging.getLogger(__name__)

PROMPT_GUARD_MODEL = "meta-llama/llama-prompt-guard-2-86m"
_BENIGN = frozenset({"benign", "safe", "label_0", "0"})
_ATTACK = frozenset({"malicious", "injection", "jailbreak", "unsafe", "label_1", "1"})


def parse_score(content: str) -> float:
    """The score in a Prompt Guard reply. Raises InjectionClassifierError if there is none."""
    text = content.strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        value = text
    if isinstance(value, dict):
        value = value.get("score", value.get("label"))
    if isinstance(value, bool):
        value = str(value)
    if isinstance(value, int | float):
        score = float(value)
        if 0.0 <= score <= 1.0:
            return score
        msg = f"score out of range: {score}"
        raise InjectionClassifierError(msg)
    if isinstance(value, str):
        label = value.strip().strip(".").lower()
        if label in _BENIGN:
            return 0.0
        if label in _ATTACK:
            return 1.0
    msg = "the reply holds no score"
    raise InjectionClassifierError(msg)


class GroqPromptGuard:
    """Score texts with Llama Prompt Guard 2 on Groq."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        api_key: SecretStr,
        *,
        model: str = PROMPT_GUARD_MODEL,
        base_url: str = GROQ_BASE_URL,
        max_concurrency: int = 4,
        cache_size: int = 2048,
        max_chars: int = 2000,
    ) -> None:
        if not api_key.get_secret_value():
            msg = "the Groq API key is empty"
            raise ValueError(msg)
        if max_concurrency < 1 or cache_size < 0 or max_chars < 1:
            msg = "max_concurrency and max_chars must be at least 1, cache_size at least 0"
            raise ValueError(msg)
        self._http = http
        self._api_key = api_key
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._gate = asyncio.Semaphore(max_concurrency)
        self._cache: OrderedDict[str, float] = OrderedDict()
        self._cache_size = cache_size
        self._max_chars = max_chars

    def __repr__(self) -> str:
        return f"GroqPromptGuard(url={self._url!r}, model={self.model!r})"

    async def injection_score(self, text: str) -> float:
        sent = text[: self._max_chars]
        cached = self._cache.get(sent)
        if cached is not None:
            self._cache.move_to_end(sent)
            return cached
        async with self._gate:
            score = await self._ask(sent)
        if self._cache_size:
            self._cache[sent] = score
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return score

    async def _ask(self, text: str) -> float:
        try:
            response = await self._http.post(
                self._url,
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                json={"model": self.model, "messages": [{"role": "user", "content": text}]},
            )
        except httpx.HTTPError as exc:
            msg = f"{type(exc).__name__} calling {self.model}"
            raise InjectionClassifierError(msg) from None
        if response.status_code != httpx.codes.OK:
            msg = f"{self.model} answered HTTP {response.status_code}"
            raise InjectionClassifierError(msg)
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            msg = f"{self.model} sent a reply without a message"
            raise InjectionClassifierError(msg) from None
        if not isinstance(content, str):
            msg = f"{self.model} sent a reply without text"
            raise InjectionClassifierError(msg)
        return parse_score(content)
