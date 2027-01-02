"""Visitors' own Groq keys (ADR-0037): used for their run only, and never left lying around."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.groq.key_check import GroqKeyCheck
from incidentpilot.adapters.redis_run_keys import RedisRunKeyStore
from incidentpilot.api import create_app
from incidentpilot.domain.material import Material
from incidentpilot.domain.ports.run_keys import RunKeyGoneError
from incidentpilot.domain.run import StepResult
from incidentpilot.orchestrator.context import StepContext
from incidentpilot.orchestrator.own_key import OwnKeyHandlers
from tests.unit.test_live_demo import Env

KEY = "gsk_" + "Abc123" * 8
SECRET = SecretStr("a-shared-webhook-secret")


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.ttl: dict[str, int] = {}

    async def set(self, name: str, value: bytes | str, ex: int) -> None:
        self.data[name] = value.encode() if isinstance(value, str) else value
        self.ttl[name] = ex

    async def mget(self, *names: str) -> list[bytes | None]:
        return [self.data.get(name) for name in names]

    async def delete(self, name: str) -> None:
        self.data.pop(name, None)


def store(redis: FakeRedis, secret: SecretStr = SECRET) -> RedisRunKeyStore:
    return RedisRunKeyStore(redis, secret)  # type: ignore[arg-type]


async def test_a_key_is_encrypted_expires_and_comes_back() -> None:
    redis, run_id = FakeRedis(), uuid4()
    await store(redis).put(run_id, SecretStr(KEY))
    assert KEY.encode() not in b"".join(redis.data.values())
    assert all(ttl > 0 for ttl in redis.ttl.values())
    held = await store(redis).get(run_id)
    assert held is not None
    assert held.get_secret_value() == KEY


async def test_a_run_whose_key_is_gone_never_falls_back_to_the_servers() -> None:
    redis, run_id = FakeRedis(), uuid4()
    keys = store(redis)
    assert await keys.get(run_id) is None  # an ordinary run
    await keys.put(run_id, SecretStr(KEY))
    with pytest.raises(RunKeyGoneError):
        await store(redis, SecretStr("another secret")).get(run_id)
    await keys.forget(run_id)
    with pytest.raises(RunKeyGoneError) as gone:
        await keys.get(run_id)
    assert KEY not in str(gone.value)


def test_keys_are_not_stored_without_a_secret_to_encrypt_them() -> None:
    with pytest.raises(ValueError, match="secret"):
        store(FakeRedis(), SecretStr(""))


async def test_steps_use_the_handlers_built_with_their_runs_key() -> None:
    redis, own, plain = FakeRedis(), uuid4(), uuid4()
    built: list[str] = []

    class Step:
        def __init__(self, name: str) -> None:
            self.name = name

        async def __call__(self, ctx: StepContext) -> StepResult:
            return StepResult(output={"by": self.name})

    def build(key: SecretStr | None, material: Material | None) -> Mapping[str, Step]:
        assert key is not None
        assert material is None
        built.append(key.get_secret_value())
        return {"logs": Step("visitor")}

    keys = store(redis)
    await keys.put(own, SecretStr(KEY))
    logs = OwnKeyHandlers({"logs": Step("server")}, keys, build).handlers()["logs"]

    async def run(run_id: UUID) -> Any:
        step = type("Step", (), {"inputs": {}})()
        context = type("Ctx", (), {"run_id": run_id, "step": step})()
        return (await logs(context)).output["by"]

    assert [await run(i) for i in (own, own, plain)] == ["visitor", "visitor", "server"]
    assert built == [KEY]  # one client per run, so its steps share one rate limit
    await keys.forget(own)
    with pytest.raises(RunKeyGoneError):
        await run(own)


async def test_the_key_check_tells_refused_from_unreachable() -> None:
    status = 200

    def groq(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        return httpx.Response(status)

    async with httpx.AsyncClient(transport=httpx.MockTransport(groq)) as http:
        check = GroqKeyCheck(http, "https://groq.test/v1")
        assert await check(SecretStr(KEY)) is True
        status = 401
        assert await check(SecretStr(KEY)) is False
        status = 500
        with pytest.raises(httpx.HTTPStatusError):
            await check(SecretStr(KEY))


def own_key_env(redis: FakeRedis, *, accepted: bool = True, daily_limit: int = 0) -> Env:
    async def check(_: SecretStr) -> bool:
        return accepted

    return Env(daily_limit=daily_limit, own_keys=store(redis), key_check=check)


async def test_a_demo_on_an_own_key_ignores_the_daily_limit_and_leaves_no_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    redis = FakeRedis()
    env = own_key_env(redis)
    transport = httpx.ASGITransport(app=create_app(env.runs, demo=env.demo))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        assert (await client.get("/v1/demo")).json()["own_key"] is True
        free = await client.post("/v1/demo/runs", json={"preset": "charges-fail"})
        assert free.status_code == 429
        body = {"preset": "charges-fail", "groq_api_key": KEY}
        started = await client.post("/v1/demo/runs", json=body)
        assert started.status_code == 202
        await env.demo.wait()
        (run_id,) = env.store.runs
        report = await client.get(f"/v1/runs/{run_id}")
    with pytest.raises(RunKeyGoneError):
        await store(redis).get(run_id)
    saved = json.dumps([run.model_dump(mode="json") for run in env.store.runs.values()])
    for text in (started.text, report.text, saved, caplog.text):
        assert KEY not in text


async def test_bad_keys_are_refused_without_repeating_them_and_cannot_be_tested_forever() -> None:
    env = own_key_env(FakeRedis(), accepted=False)
    transport = httpx.ASGITransport(app=create_app(env.runs, demo=env.demo))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:

        async def post(key: str) -> httpx.Response:
            body = {"preset": "charges-fail", "groq_api_key": key}
            return await client.post("/v1/demo/runs", json=body)

        malformed = await post("sk-something-else")
        assert malformed.status_code == 422
        assert "sk-something-else" not in malformed.text
        answers = [await post(KEY) for _ in range(3)]
    assert [a.status_code for a in answers] == [422, 422, 429]
    assert all(KEY not in a.text for a in answers)
    assert (await env.demo.status()).current is None


async def test_a_server_without_key_storage_takes_no_keys() -> None:
    env = Env()
    assert (await env.demo.status()).own_key is False
    transport = httpx.ASGITransport(app=create_app(env.runs, demo=env.demo))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        body = {"preset": "charges-fail", "groq_api_key": KEY}
        assert (await client.post("/v1/demo/runs", json=body)).status_code == 422
