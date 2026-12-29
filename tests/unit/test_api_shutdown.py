"""The API stops in good order (ADR-0063), with a real server on a real socket."""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryRunEventLog,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.api import RunService, create_app
from incidentpilot.api.server import serve, server, until_stopping
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import Run, RunStatus


class Clock:
    def now(self) -> datetime:
        return datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def test_stopping_ends_a_live_stream_and_then_cleans_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cleaned: list[str] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        cleaned.append("the demo shop")

    store = InMemoryStateStore()
    graph = TaskGraph.of(Step(id="logs", action="logs"))
    run = Run.create(graph, created_at=Clock().now()).move_to(RunStatus.RUNNING)
    await store.save_run(run)
    runs = RunService(
        store, InMemoryRunQueue(), InMemoryIdempotencyStore(), Clock(), events=InMemoryRunEventLog()
    )
    api = server(create_app(runs, lifespan=lifespan), "127.0.0.1", free_port())
    serving = asyncio.create_task(api.serve())
    while not api.started:
        await asyncio.sleep(0.01)

    async with (
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{api.config.port}", trust_env=False) as http,
        http.stream("GET", f"/v1/runs/{run.id}/events") as stream,
    ):
        lines = stream.aiter_lines()
        assert (await anext(lines)).startswith("retry:")
        begun = time.monotonic()
        api.should_exit = True
        rest = [line async for line in lines]  # ends cleanly, not with a broken answer
        await serving

    assert time.monotonic() - begun < 5  # it used to wait for the run to end
    assert "event: end" not in rest  # the run goes on, so the browser must come back
    assert cleaned == ["the demo shop"]
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_a_stream_passes_through_until_the_server_stops() -> None:
    async def three() -> AsyncIterator[str]:
        for text in ("a", "b", "c"):
            yield text

    assert [text async for text in until_stopping(three(), asyncio.Event())] == ["a", "b", "c"]
    stopping = asyncio.Event()
    stopping.set()
    silent = until_stopping(_nothing(), stopping)
    assert [text async for text in silent] == []


async def _nothing() -> AsyncIterator[str]:
    await asyncio.sleep(3600)
    yield "never"


def test_a_server_that_cannot_start_says_so() -> None:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        raise RuntimeError("no database")
        yield

    with pytest.raises(SystemExit) as stopped:
        serve(create_app(lifespan=lifespan), "127.0.0.1", free_port())
    assert stopped.value.code
