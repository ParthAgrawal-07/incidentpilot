"""The guard that keeps offline tests away from real LLMs (IP-20)."""

from __future__ import annotations

import httpx
import pytest

from tests.support.no_live_llm import CANARY, LiveLLMCallError, selects_live


def test_a_real_request_to_groq_fails_the_test_before_leaving_the_machine() -> None:
    with httpx.Client() as client, pytest.raises(LiveLLMCallError, match=r"api\.groq\.com"):
        client.post("https://api.groq.com/openai/v1/chat/completions", json={})


async def test_async_requests_are_guarded_too() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(LiveLLMCallError, match=r"openai\.com"):
            await client.get("https://api.openai.com/v1/models")


def test_sending_the_canary_key_anywhere_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", CANARY)
    with httpx.Client() as client, pytest.raises(LiveLLMCallError, match="canary"):
        client.get("https://proxy.invalid/v1", headers={"Authorization": f"Bearer {CANARY}"})


def test_mocked_transports_are_untouched() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True}))
    with httpx.Client(transport=transport) as client:
        assert client.get("https://api.groq.com/x").json() == {"ok": True}


@pytest.mark.parametrize(
    ("expr", "live"),
    [
        ("live", True),
        ("live or unit", True),
        ("(live)", True),
        ("not live", False),
        ("not integration and not live", False),
        ("unit", False),
        ("", False),
    ],
)
def test_only_a_live_selection_turns_the_guard_off(expr: str, live: bool) -> None:
    assert selects_live(expr) is live
