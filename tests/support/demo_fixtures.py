"""Pytest plugin: the four demo services in one process, wired over in-memory ASGI transports.

Loaded from tests/conftest.py so unit, black-box and white-box tests can all use `demo`.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from demo.common.app import ServiceContext
from demo.common.faults import FaultInjector
from demo.services import gateway, inventory, orders, payments


class HostRouter(httpx.AsyncBaseTransport):
    """Send each request to the in-process app named by the URL host."""

    def __init__(self) -> None:
        self.apps: dict[str, httpx.ASGITransport] = {}

    def add(self, host: str, app: FastAPI) -> None:
        self.apps[host] = httpx.ASGITransport(app=app)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.apps[request.url.host].handle_async_request(request)


@dataclass
class Demo:
    contexts: dict[str, ServiceContext]
    clients: dict[str, TestClient]


def _ctx(name: str, router: HostRouter, config: dict[str, str]) -> ServiceContext:
    return ServiceContext(
        name=name,
        config=config,
        faults=FaultInjector(rng=random.Random(1)),
        timeout_s=0.2,
        transport=router,
    )


@pytest.fixture
def demo() -> Iterator[Demo]:
    router = HostRouter()
    contexts = {
        "gateway": _ctx("gateway", router, {"orders_url": "http://orders"}),
        "orders": _ctx(
            "orders",
            router,
            {
                "inventory_url": "http://inventory",
                "payments_url": "http://payments",
                "unit_price": "10",
            },
        ),
        "payments": _ctx("payments", router, {"fee_percent": "2.5"}),
        "inventory": _ctx("inventory", router, {"default_stock": "5"}),
    }
    builders = {
        "gateway": gateway.build,
        "orders": orders.build,
        "payments": payments.build,
        "inventory": inventory.build,
    }
    apps = {name: builders[name](ctx) for name, ctx in contexts.items()}
    for name, app in apps.items():
        router.add(name, app)
    clients = {name: TestClient(app) for name, app in apps.items()}
    yield Demo(contexts=contexts, clients=clients)
    for client in clients.values():
        client.close()
