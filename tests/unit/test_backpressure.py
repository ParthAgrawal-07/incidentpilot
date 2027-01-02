"""What the API does when there is more to do than it can take, and with failed runs (ADR-0065)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.responses import StreamingResponse
from pydantic import SecretStr
from starlette.types import Send

from incidentpilot.__main__ import main
from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryRunEventLog,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.api import RunService, create_app
from incidentpilot.config import Settings
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import planning_graph
from incidentpilot.domain.plans import Plan
from incidentpilot.domain.run import Run, RunStatus

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
ALERT = Alert(name="HighErrorRate", service="payments", severity=Severity.CRITICAL, starts_at=NOW)
HOOK = {"Authorization": "Bearer hook-secret"}


class Clock:
    def now(self) -> datetime:
        return NOW


def service(most_waiting: int = 2) -> RunService:
    return RunService(
        InMemoryStateStore(),
        InMemoryRunQueue(),
        InMemoryIdempotencyStore(),
        Clock(),
        events=InMemoryRunEventLog(),
        most_waiting=most_waiting,
    )


def client(runs: RunService, **options: Any) -> httpx.AsyncClient:
    app = create_app(runs, webhook_secret=SecretStr("hook-secret"), **options)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api")


async def start(http: httpx.AsyncClient, key: str) -> httpx.Response:
    body = {"alert": ALERT.model_dump(mode="json")}
    return await http.post("/v1/runs", json=body, headers={"Idempotency-Key": key})


async def test_new_runs_are_refused_while_too_many_wait() -> None:
    runs = service()
    async with client(runs) as http:
        assert [(await start(http, key)).status_code for key in ("a", "b")] == [202, 202]
        refused = await start(http, "c")
        assert refused.status_code == 503
        assert refused.json()["type"] == "urn:incidentpilot:problem:queue-full"
        assert refused.headers["retry-after"] == "60"
        assert (await start(http, "a")).status_code == 200  # what did start is still answered

        assert await runs.queue.claim(9.0, 0) is not None  # a worker takes one
        assert (await start(http, "c")).status_code == 202  # the same key works now


async def test_alertmanager_is_asked_to_send_the_alerts_again() -> None:
    runs = service()
    alerts = [
        {
            "status": "firing",
            "labels": {"alertname": "HighErrorRate", "service": name},
            "annotations": {},
            "startsAt": "2026-12-28T09:00:00Z",
            "fingerprint": name,
        }
        for name in ("orders", "payments", "inventory")
    ]
    payload = {
        "version": "4",
        "status": "firing",
        "receiver": "r",
        "groupKey": "g",
        "alerts": alerts,
    }
    async with client(runs) as http:
        full = await http.post("/v1/webhooks/alertmanager", json=payload, headers=HOOK)
        assert full.status_code == 503
        await runs.queue.claim(9.0, 0)
        again = await http.post("/v1/webhooks/alertmanager", json=payload, headers=HOOK)
    assert again.status_code == 202
    assert [one["duplicate"] for one in again.json()["alerts"]] == [True, True, False]


async def test_no_limit_when_it_is_switched_off() -> None:
    async with client(service(most_waiting=0)) as http:
        answers = [(await start(http, str(n))).status_code for n in range(5)]
    assert answers == [202] * 5
    assert Settings(_env_file=None).most_waiting_runs == 100


async def test_a_live_stream_too_many_is_refused() -> None:
    runs = service()
    async with client(runs, most_streams=0) as http:
        run_id = (await start(http, "a")).json()["id"]
        refused = await http.get(f"/v1/runs/{run_id}/events")
        assert refused.status_code == 503
        assert refused.json()["type"] == "urn:incidentpilot:problem:too-many-streams"
        assert (await http.get(f"/v1/runs/{run_id}")).status_code == 200


async def test_stream_cap_includes_responses_whose_body_has_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = service()
    app = create_app(runs, most_streams=1)
    started, release = asyncio.Event(), asyncio.Event()
    first = True
    stream_response = StreamingResponse.stream_response

    async def hold_first_response(response: StreamingResponse, send: Send) -> None:
        nonlocal first
        if first:
            first = False
            started.set()
            await release.wait()
        await stream_response(response, send)

    monkeypatch.setattr(StreamingResponse, "stream_response", hold_first_response)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as http:
        run = Run.create(planning_graph(ALERT), created_at=NOW).move_to(RunStatus.RUNNING)
        run = run.move_to(RunStatus.FAILED, "worker failure")
        await runs.store.save_run(run)
        path = f"/v1/runs/{run.id}/events"
        pending = asyncio.create_task(http.get(path))
        try:
            await asyncio.wait_for(started.wait(), 1)
            app.state.stopping.set()
            response = await asyncio.wait_for(http.get(path), 1)
            assert response.status_code == 503
            assert response.json()["type"] == "urn:incidentpilot:problem:too-many-streams"
            assert response.headers["retry-after"] == "60"
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            release.set()

        assert app.state.streams.open == 0
        # A disconnected first caller freed the place; a completed stream does the same.
        assert (await http.get(path)).status_code == 200
        assert app.state.streams.open == 0


def test_the_command_lists_failed_runs_and_starts_one_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = Run.create(planning_graph(ALERT), created_at=NOW).move_to(RunStatus.RUNNING)
    failed = run.move_to(RunStatus.FAILED, "worker failure: OSError")
    asked: list[UUID | None] = []

    async def fake(again: UUID | None) -> list[Run]:
        asked.append(again)
        if again is not None and again != failed.id:
            raise LookupError(f"{again} is not a failed run")
        return [failed]

    monkeypatch.setattr("incidentpilot.bootstrap.logs", lambda _command: None)
    monkeypatch.setattr("incidentpilot.bootstrap.failed_runs", fake)
    assert main(["failed"]) == 0
    line = capsys.readouterr().out
    assert line.split() == [
        *(str(failed.id), "2026-12-28", "09:00", "HighErrorRate", "on", "payments:"),
        *("worker", "failure:", "OSError"),
    ]
    assert main(["failed", str(failed.id)]) == 0
    assert asked == [None, failed.id]
    for wrong in ("not-an-id", str(uuid4())):
        with pytest.raises(SystemExit):
            main(["failed", wrong])


def test_the_command_does_not_tell_what_a_private_run_is_about(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = Run.create(planning_graph(ALERT, private=True), created_at=NOW)
    failed = run.move_to(RunStatus.RUNNING).move_to(RunStatus.FAILED, "worker failure: OSError")

    async def fake(_: UUID | None) -> list[Run]:
        return [failed]

    monkeypatch.setattr("incidentpilot.bootstrap.logs", lambda _command: None)
    monkeypatch.setattr("incidentpilot.bootstrap.failed_runs", fake)
    assert main(["failed"]) == 0
    line = capsys.readouterr().out
    assert "a private investigation: worker failure" in line
    assert ALERT.service not in line


def test_the_command_shows_and_changes_a_plan(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held = {"ada@example.org": Plan.FREE}

    async def fake(email: str, plan: Plan | None) -> Plan | None:
        if email in held and plan is not None:
            held[email] = plan
        return held.get(email)

    monkeypatch.setattr("incidentpilot.bootstrap.logs", lambda _command: None)
    monkeypatch.setattr("incidentpilot.bootstrap.account_plan", fake)
    for words in (["plan", "ada@example.org"], ["plan", "ada@example.org", "pro"]):
        assert main(words) == 0
    assert capsys.readouterr().out.split() == ["free", "pro"]
    with pytest.raises(SystemExit):
        main(["plan", "nobody@example.org"])
