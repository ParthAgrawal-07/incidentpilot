"""Fail any offline test that reaches a real LLM (IP-20, ADR-0022).

Loaded for every pytest run. Unless the run selects live tests (``-m live``), every real
httpx request to an LLM provider's host fails the test, and so does any request that carries
the CI canary key. PR CI sets ``GROQ_API_KEY`` to ``CANARY``: if any code reads the key and
sends it anywhere, the request is refused before it leaves the machine, whatever the host.
Mocked transports (``httpx.MockTransport``) are not affected; they never touch the network.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

CANARY = "ci-canary-not-a-real-key"
LLM_HOSTS = ("groq.com", "openai.com", "anthropic.com", "together.ai", "fireworks.ai")


class LiveLLMCallError(AssertionError):
    """An offline test tried to call a real LLM, or sent the canary key."""


def _blocked(request: httpx.Request) -> str | None:
    host = request.url.host
    if any(host == h or host.endswith("." + h) for h in LLM_HOSTS):
        return f"a request to {host}"
    key = os.environ.get("GROQ_API_KEY", "")
    if key == CANARY and any(CANARY in value for value in request.headers.values()):
        return f"the canary GROQ_API_KEY in a request to {host}"
    return None


def selects_live(markexpr: str) -> bool:
    """True when a ``-m`` expression asks for live tests (not just mentions them)."""
    words = markexpr.replace("(", " ").replace(")", " ").split()
    return any(w == "live" and (i == 0 or words[i - 1] != "not") for i, w in enumerate(words))


def _guarded(original: Any) -> Any:
    def handle(self: Any, request: httpx.Request) -> Any:
        reason = _blocked(request)
        if reason is not None:
            raise LiveLLMCallError(f"offline test made {reason}; live LLM calls run nightly only")
        return original(self, request)

    return handle


@pytest.fixture(autouse=True, scope="session")
def _no_live_llm(request: pytest.FixtureRequest) -> Iterator[None]:
    if selects_live(str(request.config.getoption("markexpr") or "")):
        yield
        return
    patch = pytest.MonkeyPatch()
    patch.setattr(
        httpx.HTTPTransport, "handle_request", _guarded(httpx.HTTPTransport.handle_request)
    )
    patch.setattr(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        _guarded(httpx.AsyncHTTPTransport.handle_async_request),
    )
    try:
        yield
    finally:
        patch.undo()
