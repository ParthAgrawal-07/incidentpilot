"""Running several workers and API processes (ADR-0049): drain, heartbeats, readiness, salts."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.heartbeats import InMemoryHeartbeats
from incidentpilot.adapters.memory import InMemoryIdempotencyStore, InMemoryRunQueue
from incidentpilot.api import create_app
from incidentpilot.api.salt import salted, shared_salt
from incidentpilot.config import Settings
from incidentpilot.domain.run import RunStatus
from incidentpilot.orchestrator import Worker
from incidentpilot.orchestrator.worker import default_worker_id
from tests.support.orchestration import ManualMonotonic, Recorder, harness, new_run, step
from tests.unit import test_api

DAY = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)


# ---------- the shared salt ----------


async def test_every_process_gets_the_same_salt_for_the_day() -> None:
    store = InMemoryIdempotencyStore()
    first = await shared_salt(store, "auth", DAY)
    second = await shared_salt(store, "auth", DAY + timedelta(hours=10))
    assert first == second
    assert len(first) == 32


async def test_the_salt_changes_every_day_and_per_use() -> None:
    store = InMemoryIdempotencyStore()
    today = await shared_salt(store, "auth", DAY)
    assert await shared_salt(store, "auth", DAY + timedelta(days=1)) != today
    assert await shared_salt(store, "demo", DAY) != today


async def test_two_processes_hash_a_visitor_alike() -> None:
    store = InMemoryIdempotencyStore()
    one = await salted(store, "demo", DAY, "203.0.113.7")
    two = await salted(store, "demo", DAY, "203.0.113.7")
    assert one == two
    assert len(one) == 32
    assert "203.0.113.7" not in one
    assert await salted(store, "demo", DAY, "203.0.113.8") != one


# ---------- heartbeats ----------


async def test_heartbeats_expire() -> None:
    clock = ManualMonotonic()
    beats = InMemoryHeartbeats(monotonic=clock)
    await beats.beat("b", 10)
    await beats.beat("a", 30)
    assert await beats.alive() == ["a", "b"]
    clock.advance(15)
    assert await beats.alive() == ["a"]
    await beats.gone("a")
    assert await beats.alive() == []


def test_a_worker_id_names_the_host_and_process() -> None:
    assert default_worker_id().endswith(f"-{os.getpid()}")


async def test_a_worker_beats_while_it_works_and_is_gone_after() -> None:
    beats = InMemoryHeartbeats()
    h = harness()
    worker = Worker(
        InMemoryRunQueue(), h.store, h.scheduler, wait_s=0.0, heartbeats=beats, worker_id="w1"
    )
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_forever(stop))
    for _ in range(20):
        await asyncio.sleep(0)
        if await beats.alive():
            break
    assert await beats.alive() == ["w1"]
    stop.set()
    await asyncio.wait_for(task, 2)
    assert await beats.alive() == []


async def test_a_failing_heartbeat_store_does_not_stop_the_worker(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken(InMemoryHeartbeats):
        async def beat(self, worker_id: str, ttl_s: float) -> None:
            raise ConnectionError

        async def gone(self, worker_id: str) -> None:
            raise ConnectionError

    h = harness()
    queue = InMemoryRunQueue()
    worker = Worker(queue, h.store, h.scheduler, wait_s=0.0, heartbeats=Broken())
    run = new_run(step("a"))
    await worker.submit(run)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_forever(stop))
    for _ in range(200):
        await asyncio.sleep(0)
        if h.store.runs[run.id].status is RunStatus.SUCCEEDED:
            break
    stop.set()
    assert await asyncio.wait_for(task, 2) == 1
    assert any("could not record the heartbeat" in m for m in caplog.messages)
    assert any("could not remove the heartbeat" in m for m in caplog.messages)


# ---------- draining on stop ----------


async def drained(drain_s: float) -> tuple[int, RunStatus, InMemoryRunQueue, Recorder]:
    recorder = Recorder(script={"slow": [0.3]})
    h = harness(recorder)
    queue = InMemoryRunQueue()
    worker = Worker(queue, h.store, h.scheduler, wait_s=0.0)
    run = new_run(step("slow"))
    await worker.submit(run)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_forever(stop, drain_s=drain_s))
    for _ in range(100):
        await asyncio.sleep(0)
        if recorder.running:
            break
    assert recorder.running == 1
    stop.set()
    finished = await asyncio.wait_for(task, 5)
    return finished, h.store.runs[run.id].status, queue, recorder


async def test_a_stopping_worker_lets_the_run_finish_within_the_drain_time() -> None:
    finished, status, queue, _ = await drained(drain_s=5.0)
    assert finished == 1
    assert status is RunStatus.SUCCEEDED
    assert not queue.pending


async def test_a_run_longer_than_the_drain_time_goes_back_to_the_queue() -> None:
    finished, status, queue, recorder = await drained(drain_s=0.01)
    assert finished == 0
    assert status is not RunStatus.SUCCEEDED
    assert len(queue.pending) == 1
    assert recorder.running == 0


async def test_a_handed_back_run_is_finished_by_the_next_worker() -> None:
    recorder = Recorder(script={"slow": [0.3]})
    h = harness(recorder)
    queue = InMemoryRunQueue()
    run = new_run(step("slow"))
    first = Worker(queue, h.store, h.scheduler, wait_s=0.0)
    await first.submit(run)
    stop = asyncio.Event()
    task = asyncio.create_task(first.run_forever(stop, drain_s=0.01))
    for _ in range(100):
        await asyncio.sleep(0)
        if recorder.running:
            break
    stop.set()
    await asyncio.wait_for(task, 5)
    second = Worker(queue, h.store, h.scheduler, wait_s=0.0)
    finished = await second.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert recorder.attempts_of("slow") == 2


async def test_an_idle_worker_stops_at_once() -> None:
    h = harness()
    worker = Worker(InMemoryRunQueue(), h.store, h.scheduler, wait_s=0.0)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_forever(stop, drain_s=30))
    await asyncio.sleep(0)
    stop.set()
    assert await asyncio.wait_for(task, 2) == 0


# ---------- several workers, one queue ----------


async def test_three_workers_share_a_queue_and_run_each_run_once() -> None:
    recorder = Recorder(script={f"s{n}": [0.01] for n in range(9)})
    h = harness(recorder)
    queue = InMemoryRunQueue()
    workers = [Worker(queue, h.store, h.scheduler, wait_s=0.0, worker_id=f"w{n}") for n in range(3)]
    runs = [new_run(step(f"s{n}")) for n in range(9)]
    for run in runs:
        await workers[0].submit(run)
    stop = asyncio.Event()
    tasks = [asyncio.create_task(w.run_forever(stop)) for w in workers]
    for _ in range(2000):
        await asyncio.sleep(0.001)
        if all(h.store.runs[r.id].status is RunStatus.SUCCEEDED for r in runs):
            break
    stop.set()
    counts = await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert sum(counts) == 9
    assert sorted(s for s, _ in recorder.calls) == sorted(f"s{n}" for n in range(9))
    assert sum(1 for c in counts if c > 0) >= 2


# ---------- readiness ----------


@pytest.fixture
def env() -> test_api.Env:
    return test_api.Env(FakeLLM(responder=lambda _: test_api.PLAN))


@pytest.fixture
async def client(env: test_api.Env) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(env.service), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


async def test_ready_when_every_store_answers(env: test_api.Env, client: httpx.AsyncClient) -> None:
    async def fine() -> None:
        return None

    beats = InMemoryHeartbeats()
    await beats.beat("w1", 30)
    env.service.probes = {"postgres": fine, "redis": fine}
    env.service.heartbeats = beats
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"postgres": "ok", "redis": "ok"},
        "workers": ["w1"],
    }


async def test_not_ready_when_a_store_fails_or_hangs(
    env: test_api.Env, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down() -> None:
        raise ConnectionRefusedError

    async def hangs() -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr("incidentpilot.api.app.READY_TIMEOUT_S", 0.05)
    env.service.probes = {"postgres": down, "redis": hangs}
    response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {
        "postgres": "ConnectionRefusedError",
        "redis": "TimeoutError",
    }


async def test_no_workers_still_means_ready(env: test_api.Env, client: httpx.AsyncClient) -> None:
    env.service.heartbeats = InMemoryHeartbeats()
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json()["workers"] == []


async def test_a_broken_heartbeat_store_makes_the_api_not_ready(
    env: test_api.Env, client: httpx.AsyncClient
) -> None:
    class Broken(InMemoryHeartbeats):
        async def alive(self) -> list[str]:
            raise ConnectionError

    env.service.heartbeats = Broken()
    response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"heartbeats": "ConnectionError"}


async def test_the_liveness_check_stays_simple(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}


def test_the_drain_time_is_bounded() -> None:
    assert Settings(_env_file=None).worker_drain_s == 25.0
    with pytest.raises(ValueError, match="less than or equal to 600"):
        Settings(_env_file=None, worker_drain_s=601)
