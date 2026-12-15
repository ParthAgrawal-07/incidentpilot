"""ServiceContext keeps one pooled HTTP client per service and closes it on shutdown."""

import httpx
from fastapi.testclient import TestClient

from demo.common.app import ServiceContext, create_app


def _ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True})


async def test_downstream_calls_share_one_client() -> None:
    ctx = ServiceContext(name="orders", config={}, transport=httpx.MockTransport(_ok))

    await ctx.call("inventory", "GET", "http://inventory/stock/a")
    first = ctx.client
    await ctx.call("payments", "POST", "http://payments/charge", json={"amount": 1})

    assert ctx.client is first


async def test_closing_drops_the_client_and_the_next_call_makes_a_new_one() -> None:
    ctx = ServiceContext(name="orders", config={}, transport=httpx.MockTransport(_ok))
    first = ctx.client

    await ctx.aclose()
    await ctx.aclose()  # closing twice is harmless

    assert first.is_closed
    response = await ctx.call("inventory", "GET", "http://inventory/stock/a")
    assert response.status_code == 200
    assert ctx.client is not first


async def test_a_client_closed_elsewhere_is_replaced() -> None:
    ctx = ServiceContext(name="orders", config={}, transport=httpx.MockTransport(_ok))
    first = ctx.client
    await first.aclose()

    assert ctx.client is not first
    assert not ctx.client.is_closed


def test_app_shutdown_closes_the_client() -> None:
    ctx = ServiceContext(name="orders", config={}, transport=httpx.MockTransport(_ok))
    with TestClient(create_app(ctx)):
        client = ctx.client
    assert client.is_closed
