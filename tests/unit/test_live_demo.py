"""The public live demo (ADR-0036): one at a time, capped, and it always cleans up."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from incidentpilot.adapters.demo_environment import HttpDemoEnvironment
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.agents.planner import Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.api import RunService, create_app
from incidentpilot.api.app import DEMO_VISITOR
from incidentpilot.api.demo import (
    PRESETS,
    DemoBusyError,
    DemoLimitError,
    DemoService,
    DemoStage,
    KeyCheck,
    UnknownPresetError,
)
from incidentpilot.api.schemas import AlertmanagerPayload
from incidentpilot.api.service import OwnKeys
from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.run import RunStatus

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.time = NOW

    def now(self) -> datetime:
        return self.time


class Shop:
    """A DemoEnvironment that records what happened to it."""

    def __init__(self, *, refuses: bool = False) -> None:
        self.log: list[str] = []
        self.refuses = refuses

    @contextlib.asynccontextmanager
    async def traffic(self) -> AsyncIterator[None]:
        self.log.append("traffic on")
        try:
            yield
        finally:
            self.log.append("traffic off")

    async def break_service(
        self, service: str, fault: str, params: dict[str, float | str], duration_s: float
    ) -> None:
        if self.refuses:
            raise httpx.ConnectError("no shop")
        self.log.append(f"{fault} on {service}")

    async def restore(self) -> bool:
        self.log.append("restored")
        return True


class Env:
    def __init__(
        self,
        shop: Shop | None = None,
        *,
        daily_limit: int = 20,
        visitor_limit: int = 3,
        own_keys: OwnKeys | None = None,
        key_check: KeyCheck | None = None,
    ) -> None:
        names = ("gateway", "orders", "inventory", "payments")
        self.clock = Clock()
        self.store = InMemoryStateStore()
        self.queue = InMemoryRunQueue()
        self.shop = shop or Shop()
        self.stages: list[DemoStage] = []
        self.runs = RunService(
            Planner(FakeLLM(responder=self._plan), PromptRegistry()),
            ServiceCatalog.of(*(ServiceInfo(name=name) for name in names)),
            self.store,
            self.queue,
            InMemoryIdempotencyStore(),
            self.clock,
            alerts_start_runs=False,
            own_keys=own_keys,
        )
        self.gate = asyncio.Event()
        self.gate.set()
        self.demo = DemoService(
            self.runs,
            self.shop,
            daily_limit=daily_limit,
            visitor_limit=visitor_limit,
            own_key_limit=2,
            key_check=key_check,
            sleep=self._sleep,
        )

    @staticmethod
    def _plan(_: Any) -> dict[str, Any]:
        step = {"id": "logs-payments", "kind": "logs", "service": "payments", "question": "?"}
        return {"rationale": "look", "steps": [step]}

    async def _sleep(self, _: float) -> None:
        current = self.demo.status().current
        assert current is not None
        if not self.stages or self.stages[-1] is not current.stage:
            self.stages.append(current.stage)
        if current.stage is DemoStage.INVESTIGATING:
            self._finish_runs()
        await self.gate.wait()
        await asyncio.sleep(0)

    def _finish_runs(self) -> None:
        for run_id, run in self.store.runs.items():
            self.store.runs[run_id] = run.model_copy(update={"status": RunStatus.SUCCEEDED})

    async def play(self, preset: str = "charges-fail", visitor: str = "a") -> None:
        await self.demo.start(preset, visitor)
        await self.demo.wait()


async def test_a_demo_breaks_the_shop_investigates_and_restores_it() -> None:
    env = Env()
    await env.play("orders-time-out")

    assert env.stages == list(DemoStage)
    assert env.shop.log == [
        "traffic on",
        "dependency_timeout on orders",
        "traffic off",
        "restored",
    ]
    assert len(env.store.runs) == 1
    assert env.demo.status().current is None


async def test_only_one_demo_runs_at_a_time() -> None:
    env = Env()
    env.gate.clear()
    await env.demo.start("charges-fail", "a")
    with pytest.raises(DemoBusyError):
        await env.demo.start("stock-is-slow", "b")
    env.gate.set()
    await env.demo.wait()
    await env.play(visitor="b")
    assert len(env.store.runs) == 2


async def test_the_daily_limit_holds_for_everyone_and_resets_the_next_day() -> None:
    env = Env(daily_limit=2)
    await env.play(visitor="a")
    await env.play(visitor="b")
    with pytest.raises(DemoLimitError):
        await env.demo.start("charges-fail", "c")
    env.clock.time = datetime(2026, 12, 20, tzinfo=UTC)
    await env.play(visitor="c")
    assert len(env.store.runs) == 3


async def test_the_visitor_limit_leaves_other_visitors_alone() -> None:
    env = Env(visitor_limit=1)
    await env.play(visitor="a")
    with pytest.raises(DemoLimitError):
        await env.demo.start("charges-fail", "a")
    await env.play(visitor="b")
    assert len(env.store.runs) == 2


async def test_a_demo_that_cannot_start_gives_its_slot_back_and_says_so() -> None:
    env = Env(Shop(refuses=True), daily_limit=1)
    await env.play()
    assert env.demo.status().error
    assert env.shop.log[-1] == "restored"
    env.shop.refuses = False
    await env.play()
    assert len(env.store.runs) == 1
    assert env.demo.status().error is None


async def test_an_unknown_preset_takes_no_slot() -> None:
    env = Env(daily_limit=1)
    with pytest.raises(UnknownPresetError):
        await env.demo.start("rm -rf", "a")
    await env.play()
    assert len(env.store.runs) == 1


async def test_closing_restores_the_shop_and_frees_the_lock() -> None:
    env = Env()
    env.gate.clear()
    await env.demo.start("charges-fail", "a")
    await asyncio.sleep(0)
    await env.demo.aclose()  # the gate is still closed: a cooldown would hang here
    assert env.shop.log[-1] == "restored"
    env.gate.set()
    await env.play(visitor="b")


async def test_alertmanager_starts_no_runs_on_a_demo_server() -> None:
    env = Env()
    payload = AlertmanagerPayload.model_validate(
        {
            "version": "4",
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "HighErrorRate", "service": "payments"},
                    "annotations": {},
                    "startsAt": NOW.isoformat(),
                    "fingerprint": "f",
                }
            ],
        }
    )
    assert [o.ignored for o in await env.runs.from_alertmanager(payload)] == ["demo server"]
    assert not env.store.runs


async def test_the_api_starts_and_reports_a_demo() -> None:
    env = Env(visitor_limit=1)
    env.gate.clear()
    transport = httpx.ASGITransport(app=create_app(env.runs, demo=env.demo))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        listed = (await client.get("/v1/demo")).json()
        assert [p["id"] for p in listed["presets"]] == list(PRESETS)
        assert not {"fault", "params"} & set(listed["presets"][0])  # no spoilers

        async def start(preset: str, visitor: str = "a") -> httpx.Response:
            return await client.post(
                "/v1/demo/runs", json={"preset": preset}, headers={DEMO_VISITOR: visitor}
            )

        assert (await start("nope")).status_code == 404
        begun = await start("charges-fail")
        assert begun.status_code == 202
        assert begun.json()["current"] == {
            "preset": "charges-fail",
            "stage": "warming_up",
            "run_id": None,
        }
        assert (await start("charges-fail", "b")).status_code == 409
        env.gate.set()
        await env.demo.wait()
        assert (await start("charges-fail")).status_code == 429


async def test_the_demo_is_off_by_default() -> None:
    transport = httpx.ASGITransport(app=create_app(Env().runs))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        assert (await client.get("/v1/demo")).status_code == 404
        assert (await client.post("/v1/demo/runs", json={"preset": "x"})).status_code == 404


async def test_the_http_environment_talks_to_the_shop() -> None:
    seen: list[str] = []

    def shop(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.host}{request.url.path}")
        if request.url.host == "orders":
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(shop)) as http:
        environment = HttpDemoEnvironment(
            http, "http://{service}:8000", ["orders", "payments"], interval_s=0
        )
        async with environment.traffic():
            await asyncio.sleep(0.01)
        assert "GET gateway/checkout" in seen
        seen.clear()
        await environment.break_service("payments", "bad_config", {"key": "k"}, 5)
        assert not await environment.restore()
    assert seen == [
        "POST payments/inject-fault",
        "POST orders/clear-faults",
        "POST payments/clear-faults",
    ]


async def test_immediate_shutdown_does_not_orphan_the_demo_lock() -> None:
    env = Env()
    await env.demo.start("charges-fail", "a")
    await env.demo.aclose()
    assert env.demo.status().current is None
    await env.play(visitor="b")


@pytest.mark.parametrize("recovers", [False, True])
async def test_an_unconfirmed_reset_retries_then_keeps_the_lock_until_expiry(
    recovers: bool,
) -> None:
    class FlakyShop(Shop):
        async def restore(self) -> bool:
            self.log.append("reset")
            return recovers and self.log.count("reset") >= 2

    env = Env(FlakyShop())
    await env.play()
    assert env.shop.log.count("reset") == 2
    if recovers:
        assert not env.demo.status().error
        await env.play(visitor="b")
    else:
        assert env.demo.status().error
        with pytest.raises(DemoBusyError):
            await env.demo.start("orders-time-out", "b")


async def test_quota_store_failure_does_not_skip_shop_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = Env(Shop(refuses=True))

    async def unavailable(key: str, token: str) -> None:
        raise ConnectionError

    monkeypatch.setattr(env.runs.idempotency, "forget", unavailable)
    await env.play()
    assert env.shop.log[-1] == "restored"
    assert env.demo.status().current is None
