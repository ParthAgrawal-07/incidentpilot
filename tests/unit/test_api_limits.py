"""Request limits on /v1, and production's closed door for starting runs (ADR-0050)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.audit import InMemoryAuditLog
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import InMemoryIdempotencyStore
from incidentpilot.adapters.request_counter import InMemoryRequestCounter
from incidentpilot.api import create_app
from incidentpilot.api.limits import (
    PEER,
    PEER_FACTOR,
    VISITOR,
    WEBHOOK_PATH,
    ApiLimits,
    Caller,
    Group,
    caller_of,
    group_of,
)
from incidentpilot.bootstrap import create_api
from incidentpilot.config import Environment, Settings
from incidentpilot.domain.audit import Outcome
from incidentpilot.domain.ports.request_counter import Count
from tests.support.contracts import Advance, RequestCounterContract
from tests.support.orchestration import ManualMonotonic
from tests.support.tools import FakeTools
from tests.unit import test_api

LIMITS = {Group.READ: 3, Group.WRITE: 2, Group.WEBHOOK: 1}


class TestInMemoryRequestCounter(RequestCounterContract):
    @pytest.fixture
    def clock(self) -> ManualMonotonic:
        return ManualMonotonic()

    @pytest.fixture
    def counter(self, clock: ManualMonotonic) -> InMemoryRequestCounter:
        return InMemoryRequestCounter(monotonic=clock)

    @pytest.fixture
    def advance(self, clock: ManualMonotonic) -> Advance:
        async def move(seconds: float) -> None:
            clock.advance(seconds)

        return move


async def test_made_up_addresses_cannot_fill_memory() -> None:
    clock = ManualMonotonic()
    counter = InMemoryRequestCounter(max_keys=2, monotonic=clock)
    await counter.hit("old", 10)
    await counter.hit("kept", 60)
    await counter.hit("new", 60)  # full, nothing expired: the one that ends first goes
    assert (await counter.hit("kept", 60)).seen == 2
    clock.advance(61)
    await counter.hit("later", 60)  # everything expired goes at once
    assert (await counter.hit("kept", 60)).seen == 1
    with pytest.raises(ValueError, match="at least 1"):
        InMemoryRequestCounter(max_keys=0)


# ---------- which limit, and whose ----------


@pytest.mark.parametrize(
    ("method", "path", "group"),
    [
        ("GET", "/v1/runs/x", Group.READ),
        ("HEAD", "/v1/runs/x", Group.READ),
        ("GET", "/v1/nothing-here", Group.READ),
        ("POST", "/v1/runs", Group.WRITE),
        ("DELETE", "/v1/runs/x", Group.WRITE),
        ("POST", "/v1/webhooks/alertmanager", Group.WEBHOOK),
        ("GET", "/healthz", None),
        ("GET", "/readyz", None),
        ("GET", "/metrics", None),
        ("GET", "/ui/app.js", None),
    ],
)
def test_requests_fall_into_groups(method: str, path: str, group: Group | None) -> None:
    assert group_of(method, path) is group


@pytest.mark.parametrize(
    ("headers", "caller"),
    [
        ({}, Caller("10.0.0.9", "10.0.0.9")),
        ({VISITOR: "203.0.113.7", PEER: "198.51.100.1"}, Caller("203.0.113.7", "198.51.100.1")),
        ({VISITOR: " ", PEER: "198.51.100.1"}, Caller("198.51.100.1", "198.51.100.1")),
        ({VISITOR: "x" * 999}, Caller("x" * 255, "10.0.0.9")),
    ],
)
def test_the_caller_is_who_the_proxy_says(headers: dict[str, str], caller: Caller) -> None:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    assert caller_of({"type": "http", "headers": raw, "client": ("10.0.0.9", 1)}) == caller


def test_a_connection_without_an_address_still_has_a_caller() -> None:
    assert caller_of({"type": "http", "headers": []}) == Caller("unknown", "unknown")


# ---------- the limits ----------


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 25, 23, 59, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at


class Seen(InMemoryRequestCounter):
    def __init__(self) -> None:
        super().__init__()
        self.keys: list[str] = []

    async def hit(self, key: str, window_s: float) -> Count:
        self.keys.append(key)
        return await super().hit(key, window_s)


async def test_made_up_visitors_still_share_their_real_address_limit() -> None:
    limits = ApiLimits(InMemoryRequestCounter(), InMemoryIdempotencyStore(), Clock(), LIMITS)
    allowed = LIMITS[Group.WRITE] * PEER_FACTOR
    waits = [
        await limits.retry_after(Group.WRITE, Caller(f"made-up-{n}", "198.51.100.1"))
        for n in range(allowed + 1)
    ]
    assert waits[:-1] == [None] * allowed
    assert waits[-1] is not None
    assert 1 <= waits[-1] <= 60
    assert await limits.retry_after(Group.WRITE, Caller("someone", "192.0.2.1")) is None


async def test_addresses_are_counted_as_hashes_that_change_daily() -> None:
    counter, clock = Seen(), Clock()
    limits = ApiLimits(counter, InMemoryIdempotencyStore(), clock, LIMITS)
    await limits.retry_after(Group.READ, Caller("203.0.113.7", "203.0.113.7"))
    clock.at += timedelta(minutes=2)
    await limits.retry_after(Group.READ, Caller("203.0.113.7", "203.0.113.7"))
    assert len(set(counter.keys)) == 2
    assert "203.0.113.7" not in "".join(counter.keys)


async def test_zero_turns_a_group_off() -> None:
    counter = Seen()
    limits = ApiLimits(counter, InMemoryIdempotencyStore(), Clock(), {Group.READ: 0})
    assert await limits.retry_after(Group.READ, Caller("a", "a")) is None
    assert await limits.retry_after(Group.WRITE, Caller("a", "a")) is None
    assert counter.keys == []


@pytest.mark.parametrize("hangs", [False, True])
async def test_a_broken_counter_lets_requests_through(
    hangs: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken(InMemoryRequestCounter):
        async def hit(self, key: str, window_s: float) -> Count:
            if hangs:
                await asyncio.sleep(30)
            raise ConnectionError

    monkeypatch.setattr("incidentpilot.api.limits.STORE_TIMEOUT_S", 0.01)
    limits = ApiLimits(Broken(), InMemoryIdempotencyStore(), Clock(), LIMITS)
    assert await limits.retry_after(Group.READ, Caller("a", "a")) is None
    assert "request limits skipped" in caplog.text


# ---------- through the API ----------


@pytest.fixture
def env() -> test_api.Env:
    return test_api.Env(FakeLLM(responder=lambda _: test_api.PLAN))


@pytest.fixture
async def client(env: test_api.Env) -> AsyncIterator[httpx.AsyncClient]:
    limits = ApiLimits(InMemoryRequestCounter(), env.idem, Clock(), LIMITS)
    app = create_app(env.service, webhook_secret=test_api.SECRET, limits=limits)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


async def test_a_caller_over_the_limit_gets_429_and_others_do_not(
    client: httpx.AsyncClient,
) -> None:
    one, other = {VISITOR: "203.0.113.7"}, {VISITOR: "203.0.113.8"}
    path = "/v1/demo"
    codes = [(await client.get(path, headers=one)).status_code for _ in range(4)]
    assert codes == [404, 404, 404, 429]
    refused = await client.get(path, headers=one)
    test_api.assert_problem(refused, 429, "too-many-requests")
    assert 1 <= int(refused.headers["retry-after"]) <= 60
    assert refused.headers["cache-control"] == "no-store"
    assert (await client.get(path, headers=other)).status_code == 404


async def test_reads_writes_and_the_webhook_are_counted_apart(client: httpx.AsyncClient) -> None:
    for _ in range(3):
        await client.get("/v1/demo")
    assert (await client.get("/v1/demo")).status_code == 429
    assert (await client.post("/v1/demo/runs", json={})).status_code == 404  # no demo here
    assert (await client.post(WEBHOOK_PATH)).status_code == 401
    assert (await client.post(WEBHOOK_PATH)).status_code == 429
    assert (await client.get("/healthz")).status_code == 200


async def test_a_refused_start_plans_nothing(env: test_api.Env, client: httpx.AsyncClient) -> None:
    for _ in range(3):
        last = await client.post("/v1/runs", json={"alert": test_api.ALERT}, headers=test_api.key())
    assert last.status_code == 429
    assert len(env.store.runs) == 2


# ---------- production without an access list ----------


async def test_production_refuses_open_starts_and_records_them(env: test_api.Env) -> None:
    env.service.audit = log = InMemoryAuditLog(100)
    app = create_app(env.service, open_starts=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        response = await c.post("/v1/runs", json={"alert": test_api.ALERT}, headers=test_api.key())
    test_api.assert_problem(response, 503, "starting-runs-disabled")
    assert not env.store.runs
    assert [e.outcome for e in await log.recent(10)] == [Outcome.DENIED]


@pytest.mark.parametrize(
    ("environment", "status"), [(Environment.PRODUCTION, 503), (Environment.LOCAL, 202)]
)
async def test_the_environment_decides_whether_starts_are_open(
    environment: Environment, status: int
) -> None:
    settings = Settings(_env_file=None, environment=environment, webhook_secret=SecretStr("s" * 32))
    app = create_api(settings, llm=FakeLLM(responder=lambda _: test_api.PLAN), tools=FakeTools({}))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as c,
    ):
        assert app.state.limits is not None
        response = await c.post("/v1/runs", json={"alert": test_api.ALERT}, headers=test_api.key())
        assert response.status_code == status
        # Alertmanager has its own secret, so real alerts still start runs.
        alert = {
            "status": "firing",
            "labels": {"alertname": "HighErrorRate", "service": "payments"},
            "startsAt": "2026-12-25T10:00:00Z",
            "fingerprint": "f1",
        }
        hook = await c.post(
            WEBHOOK_PATH,
            json={"version": "4", "status": "firing", "alerts": [alert]},
            headers={"Authorization": "Bearer " + "s" * 32},
        )
        assert hook.json()["alerts"][0]["run_id"]
