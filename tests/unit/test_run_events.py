"""Live run events (IP-22): the event stream, its HTTP route and the run timeline page."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryRunEventLog,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.agents.planner import Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.api import RunService, create_app
from incidentpilot.api.app import UI_DIR
from incidentpilot.api.events import run_events, sse_event
from incidentpilot.api.problems import PROBLEM_JSON
from incidentpilot.domain.budget import Usage
from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo
from incidentpilot.domain.events import (
    FixDecided,
    RunEvent,
    RunFinished,
    StepFinished,
    StepStarted,
)
from incidentpilot.domain.fix import Decision
from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.ports.event_log import LoggedEvent
from incidentpilot.domain.run import Run, RunStatus

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


class Clock:
    def now(self) -> datetime:
        return NOW


def run_with(status: RunStatus = RunStatus.RUNNING) -> Run:
    graph = TaskGraph.of(
        Step(id="logs-payments", action="logs", inputs={"service": "payments"}),
        Step(id="critic", action="critic", depends_on=frozenset({"logs-payments"})),
    )
    run = Run.create(graph, created_at=NOW)
    if status is RunStatus.PENDING:
        return run
    run = run.move_to(RunStatus.RUNNING)
    return run if status is RunStatus.RUNNING else run.move_to(status)


def started(run_id: UUID, step: str = "logs-payments") -> StepStarted:
    return StepStarted(run_id=run_id, at=NOW, step_id=step, attempt=1)


def finished(run_id: UUID, step: str = "logs-payments") -> StepFinished:
    return StepFinished(run_id=run_id, at=NOW, step_id=step, attempts=1)


def run_finished(run_id: UUID, status: RunStatus = RunStatus.SUCCEEDED) -> RunFinished:
    return RunFinished(run_id=run_id, at=NOW, status=status, reason=None, usage=Usage())


def parse(stream: str) -> list[dict[str, str]]:
    """Each server-sent event in the stream as its fields; comment lines are kept as ``:``."""
    events: list[dict[str, str]] = []
    for block in stream.split("\n\n"):
        if not block:
            continue
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            name, _, value = line.partition(": ") if not line.startswith(":") else (":", "", line)
            fields[name] = value
        events.append(fields)
    return events


class StatusOf:
    """What the stream asks for when it needs to know whether the run has ended."""

    def __init__(self, status: RunStatus) -> None:
        self.status = status
        self.asked = 0

    async def __call__(self, _run_id: UUID) -> RunStatus:
        self.asked += 1
        return self.status


async def collect(stream: AsyncIterator[str], limit: int = 50) -> list[str]:
    chunks: list[str] = []
    async for chunk in stream:
        chunks.append(chunk)
        if len(chunks) >= limit:
            break
    return chunks


# ---- the stream ----------------------------------------------------------------------------


def test_an_event_is_written_as_id_kind_and_json_data() -> None:
    run_id = uuid4()
    text = sse_event(LoggedEvent("7", started(run_id)))
    assert text.endswith("\n\n")
    (fields,) = parse(text)
    assert fields["id"] == "7"
    assert fields["event"] == "step_started"
    assert StepStarted.model_validate_json(fields["data"]) == started(run_id)


async def test_a_finished_run_replays_everything_then_ends() -> None:
    log = InMemoryRunEventLog()
    run_id = uuid4()
    for event in (started(run_id), finished(run_id), run_finished(run_id)):
        await log.publish(event)

    chunks = await collect(run_events(log, run_id, StatusOf(RunStatus.SUCCEEDED), wait_s=0.01))

    events = parse("".join(chunks))
    assert events[0] == {"retry": "3000"}
    assert [e.get("event") for e in events[1:]] == [
        "step_started",
        "step_finished",
        "run_finished",
        "end",
    ]
    assert [e.get("id") for e in events[1:4]] == ["1", "2", "3"]
    assert events[-1]["data"] == '{"status": "succeeded"}'


async def test_a_client_that_reconnects_gets_only_what_it_missed() -> None:
    log = InMemoryRunEventLog()
    run_id = uuid4()
    for event in (started(run_id), finished(run_id), run_finished(run_id)):
        await log.publish(event)

    stream = run_events(log, run_id, StatusOf(RunStatus.SUCCEEDED), last_event_id="2", wait_s=0.01)
    events = parse("".join(await collect(stream)))

    assert [e.get("id") for e in events if "id" in e] == ["3"]
    assert events[-1]["event"] == "end"


async def test_a_quiet_run_gets_keep_alive_lines_until_the_client_leaves() -> None:
    log = InMemoryRunEventLog()
    left = asyncio.Event()

    async def disconnected() -> bool:
        return left.is_set()

    status = StatusOf(RunStatus.RUNNING)
    stream = run_events(log, uuid4(), status, wait_s=0.01, disconnected=disconnected)
    chunks = [await anext(stream), await anext(stream), await anext(stream)]
    left.set()
    chunks += await collect(stream)

    assert chunks[1:3] == [": keep-alive\n\n", ": keep-alive\n\n"]
    assert all("event: end" not in chunk for chunk in chunks)
    assert status.asked >= 2


async def test_new_events_arrive_while_the_client_waits() -> None:
    log = InMemoryRunEventLog()
    run_id = uuid4()
    status = StatusOf(RunStatus.RUNNING)
    stream = run_events(log, run_id, status, wait_s=5.0)
    assert await anext(stream) == "retry: 3000\n\n"

    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.01)
    assert not pending.done()
    await log.publish(started(run_id))

    first = await asyncio.wait_for(pending, 1.0)
    assert "event: step_started" in first


async def test_a_run_waiting_for_a_decision_keeps_the_stream_open_until_the_decision() -> None:
    log = InMemoryRunEventLog()
    run_id = uuid4()
    await log.publish(run_finished(run_id, RunStatus.WAITING_APPROVAL))
    status = StatusOf(RunStatus.WAITING_APPROVAL)
    stream = run_events(log, run_id, status, wait_s=0.01)

    before = [await anext(stream) for _ in range(3)]
    assert "event: run_finished" in before[1]
    assert before[2] == ": keep-alive\n\n"

    status.status = RunStatus.SUCCEEDED
    await log.publish(
        FixDecided(
            run_id=run_id,
            at=NOW,
            step_id="critic-fix",
            decision=Decision.REJECTED,
            status=RunStatus.SUCCEEDED,
        )
    )
    after = parse("".join(await collect(stream)))
    assert [e.get("event") for e in after if "event" in e] == ["fix_decided", "end"]


# ---- the HTTP route ------------------------------------------------------------------------


class Env:
    def __init__(self, *, with_log: bool = True) -> None:
        self.store = InMemoryStateStore()
        self.log: InMemoryRunEventLog | None = InMemoryRunEventLog() if with_log else None
        self.service = RunService(
            Planner(FakeLLM(), PromptRegistry()),
            ServiceCatalog.of(ServiceInfo(name="payments")),
            self.store,
            InMemoryRunQueue(),
            InMemoryIdempotencyStore(),
            Clock(),
            events=self.log,
        )

    async def saved(self, run: Run, *events: RunEvent) -> Run:
        await self.store.save_run(run)
        assert self.log is not None or not events
        for event in events:
            assert self.log is not None
            await self.log.publish(event)
        return run


async def client_for(env: Env) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app(env.service), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://api")


@pytest.fixture
def env() -> Env:
    return Env()


@pytest.fixture
async def client(env: Env) -> AsyncIterator[httpx.AsyncClient]:
    async with await client_for(env) as c:
        yield c


async def test_the_events_route_streams_a_finished_run_and_ends(
    env: Env, client: httpx.AsyncClient
) -> None:
    run = run_with(RunStatus.SUCCEEDED)
    await env.saved(run, started(run.id), finished(run.id), run_finished(run.id))

    response = await client.get(f"/v1/runs/{run.id}/events")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    kinds = [e.get("event") for e in parse(response.text) if "event" in e]
    assert kinds == ["step_started", "step_finished", "run_finished", "end"]


async def test_the_events_route_resumes_after_last_event_id(
    env: Env, client: httpx.AsyncClient
) -> None:
    run = run_with(RunStatus.SUCCEEDED)
    await env.saved(run, started(run.id), finished(run.id), run_finished(run.id))

    response = await client.get(f"/v1/runs/{run.id}/events", headers={"Last-Event-ID": "1"})

    ids = [e["id"] for e in parse(response.text) if "id" in e]
    assert ids == ["2", "3"]


async def test_events_of_an_unknown_run_are_404(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/v1/runs/{uuid4()}/events")
    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM_JSON


async def test_without_an_event_log_the_route_is_503() -> None:
    env = Env(with_log=False)
    run = await env.saved(run_with(RunStatus.SUCCEEDED))
    async with await client_for(env) as client:
        response = await client.get(f"/v1/runs/{run.id}/events")
    assert response.status_code == 503
    assert response.json()["type"] == "urn:incidentpilot:problem:events-disabled"


async def test_the_run_shows_each_steps_service_and_what_it_waits_for(
    env: Env, client: httpx.AsyncClient
) -> None:
    run = await env.saved(run_with(RunStatus.RUNNING))
    steps = {s["id"]: s for s in (await client.get(f"/v1/runs/{run.id}")).json()["steps"]}
    assert steps["logs-payments"]["service"] == "payments"
    assert steps["logs-payments"]["depends_on"] == []
    assert steps["critic"]["service"] is None
    assert steps["critic"]["depends_on"] == ["logs-payments"]


async def test_the_events_route_is_in_the_openapi_document(client: httpx.AsyncClient) -> None:
    spec: dict[str, Any] = (await client.get("/openapi.json")).json()
    route = spec["paths"]["/v1/runs/{run_id}/events"]["get"]
    assert "text/event-stream" in route["responses"]["200"]["content"]
    assert "/ui" not in spec["paths"]


# ---- deciding records an event -------------------------------------------------------------


async def test_a_decision_is_published_for_the_stream(env: Env) -> None:
    from tests.unit.test_approvals import waiting_run

    run = await env.saved(waiting_run())
    done = await env.service.decide(run.id, Decision.REJECTED, "parth")

    assert env.log is not None
    (logged,) = await env.log.read(run.id)
    assert logged.event == FixDecided(
        run_id=run.id,
        at=NOW,
        step_id="critic-fix",
        decision=Decision.REJECTED,
        status=done.status,
    )


async def test_a_log_that_fails_does_not_undo_the_decision(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    from tests.unit.test_approvals import waiting_run

    class Broken(InMemoryRunEventLog):
        async def publish(self, event: RunEvent) -> None:
            raise ConnectionError("redis down")

    env.service.events = Broken()
    run = await env.saved(waiting_run())
    done = await env.service.decide(run.id, Decision.REJECTED, "parth")

    assert done.status is RunStatus.SUCCEEDED
    assert (await env.store.load_run(run.id)) == done
    assert "could not record the decision" in caplog.text


# ---- the page ------------------------------------------------------------------------------


async def test_the_page_is_served_with_a_strict_content_security_policy(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/ui")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert "frame-ancestors 'none'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert '<script src="/ui/app.js"' in response.text


@pytest.mark.parametrize(
    ("name", "media_type"), [("app.js", "text/javascript"), ("app.css", "text/css")]
)
async def test_the_pages_script_and_styles_are_served(
    client: httpx.AsyncClient, name: str, media_type: str
) -> None:
    response = await client.get(f"/ui/{name}")
    assert response.status_code == 200
    assert response.headers["content-type"] == f"{media_type}; charset=utf-8"
    assert response.content == (UI_DIR / name).read_bytes()


@pytest.mark.parametrize("name", ["index.html", "../app.py", "secrets.txt", "%2e%2e%2fapp.py"])
async def test_no_other_file_is_served(client: httpx.AsyncClient, name: str) -> None:
    response = await client.get(f"/ui/{name}")
    assert response.status_code == 404


def test_the_page_has_no_inline_code_and_writes_text_only() -> None:
    html = (UI_DIR / "index.html").read_text()
    script = (UI_DIR / "app.js").read_text()
    assert "<script>" not in html
    assert not re.search(r"\son[a-z]+=", html)  # no onclick= and the like
    assert "style=" not in html
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert unsafe not in script


def test_every_element_the_script_looks_up_is_on_the_page() -> None:
    html = (UI_DIR / "index.html").read_text()
    script = (UI_DIR / "app.js").read_text()
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    used = set(re.findall(r'\$\("([^"]+)"\)', script))
    assert used
    assert used <= ids, used - ids


def test_the_page_leads_with_the_incident_and_has_a_skip_link() -> None:
    html = (UI_DIR / "index.html").read_text()
    order = [html.index(f'id="{section}"') for section in ("headline", "decision", "evidence")]
    assert order == sorted(order)
    assert '<a class="skip" href="#headline">' in html
