"""Pages of long lists, batch loading and compressed answers (ADR-0054)."""

from __future__ import annotations

import gzip
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import brotli
import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

from incidentpilot.adapters.audit import InMemoryAuditLog
from incidentpilot.adapters.memory import InMemoryAccountStore
from incidentpilot.api.compression import BIG_BYTES, CompressionMiddleware, accepted
from incidentpilot.api.paging import decode, encode
from incidentpilot.api.problems import ProblemError
from incidentpilot.domain.accounts import StartedRun
from incidentpilot.domain.audit import AuditEvent, Outcome
from incidentpilot.domain.paging import Mark
from incidentpilot.domain.run import Run
from tests.unit import test_accounts
from tests.unit.test_accounts import ada, site

__all__ = ["ada", "site"]
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


# ---------- marks ----------


def test_a_mark_survives_the_trip_through_an_address() -> None:
    mark = Mark(NOW + timedelta(microseconds=7), uuid4())
    text = encode(mark)
    assert decode(text) == mark
    assert text.isascii()
    assert "=" not in text


@pytest.mark.parametrize(
    "bad", ["x", "!!!", "bm8", encode(Mark(NOW.replace(tzinfo=None), uuid4()))]
)
def test_a_made_up_mark_is_a_422(bad: str) -> None:
    with pytest.raises(ProblemError) as raised:
        decode(bad)
    assert raised.value.status == 422


async def test_marks_split_entries_that_share_a_time() -> None:
    store, who = InMemoryAccountStore(), uuid4()
    for _ in range(5):
        await store.add_run(who, StartedRun(run_id=uuid4(), preset="p", started_at=NOW))
    seen: list[UUID] = []
    before: Mark | None = None
    while page := await store.runs(who, 2, before):
        seen += [run.run_id for run in page]
        before = Mark(page[-1].started_at, page[-1].run_id)
    assert len(seen) == len(set(seen)) == 5


async def test_an_audit_page_goes_on_after_its_last_event_was_dropped() -> None:
    log = InMemoryAuditLog(3)
    events = [
        AuditEvent(
            at=NOW + timedelta(minutes=n), actor="a", action="runs:start", outcome=Outcome.ALLOWED
        )
        for n in range(5)
    ]
    for event in events[:3]:
        await log.record(event)
    mark = Mark(events[1].at, events[1].id)
    assert await log.recent(10, before=mark) == [events[0]]
    for event in events[3:]:
        await log.record(event)
    assert await log.recent(10, before=mark) == []


# ---------- the run history ----------


async def test_the_history_comes_in_pages_and_loads_each_page_at_once(
    site: test_accounts.Site, ada: httpx.AsyncClient
) -> None:
    (person,) = site.store.accounts
    ids: list[UUID] = []
    alert = {"preset": "charges-fail"}
    assert (await ada.post("/v1/demo/runs", json=alert)).status_code == 202
    await site.env.demo.wait()
    (first,) = site.env.store.runs.values()
    for n in range(4):
        run = first.model_copy(update={"id": uuid4()})
        await site.env.store.save_run(run)
        started = StartedRun(run_id=run.id, preset="gone", started_at=NOW - timedelta(days=n + 30))
        await site.store.add_run(person, started)
        ids.append(run.id)
    del site.env.store.runs[ids[1]]  # deleted: skipped, but the pages still join up

    asked: list[int] = []
    real = site.env.store.load_runs

    async def counted(run_ids: Any) -> list[Run]:
        asked.append(len(run_ids))
        return await real(run_ids)

    site.env.store.load_runs = counted  # type: ignore[method-assign]
    page = await ada.get("/v1/account/runs?limit=2")
    seen = [entry["run_id"] for entry in page.json()]
    while "next" in page.links:
        assert page.links["next"]["url"].startswith("/v1/account/runs?limit=2&before=")
        page = await ada.get(page.links["next"]["url"])
        seen += [entry["run_id"] for entry in page.json()]

    assert seen == [str(i) for i in (first.id, ids[0], ids[2], ids[3])]
    assert asked == [2, 2, 1]


async def test_a_short_history_has_no_next_page(ada: httpx.AsyncClient) -> None:
    page = await ada.get("/v1/account/runs")
    assert page.json() == []
    assert "link" not in page.headers
    assert (await ada.get("/v1/account/runs?before=nonsense")).status_code == 422
    assert (await ada.get("/v1/account/runs?limit=1000")).status_code == 422


# ---------- compression ----------


@pytest.mark.parametrize(
    ("header", "encoding"),
    [
        ("gzip, deflate, br", "br"),
        ("gzip", "gzip"),
        ("br;q=0, gzip;q=0.5", "gzip"),
        ("*", "br"),
        ("*;q=0", None),
        ("br;q=soon", None),
        ("identity", None),
        ("", None),
    ],
)
def test_which_encoding_a_caller_gets(header: str, encoding: str | None) -> None:
    assert accepted(header) == encoding


BODY = {"evidence": [{"line": n, "text": "charge failed: fee_fraction"} for n in range(200)]}


async def json_answer(_: Request) -> Response:
    return JSONResponse(BODY)


async def big(_: Request) -> Response:
    return PlainTextResponse("a line of a log\n" * (BIG_BYTES // 8))


async def small(_: Request) -> Response:
    return JSONResponse({"status": "ok"})


async def picture(_: Request) -> Response:
    return Response(b"\x89PNG" * 1000, media_type="image/png")


async def stream(_: Request) -> Response:
    async def events() -> AsyncIterator[str]:
        for _ in range(3):
            yield "data: " + "x" * 2000 + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@pytest.fixture
async def shrinking() -> AsyncIterator[httpx.AsyncClient]:
    routes = [Route(f"/{f.__name__}", f) for f in (json_answer, big, small, picture, stream)]
    transport = httpx.ASGITransport(app=CompressionMiddleware(Starlette(routes=routes)))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        yield client


async def raw(
    client: httpx.AsyncClient, path: str, encoding: str = "br, gzip"
) -> tuple[httpx.Headers, bytes]:
    async with client.stream("GET", path, headers={"Accept-Encoding": encoding}) as response:
        return response.headers, b"".join([part async for part in response.aiter_raw()])


async def test_a_report_is_sent_as_brotli_and_reads_the_same(shrinking: httpx.AsyncClient) -> None:
    headers, body = await raw(shrinking, "/json_answer")
    _, plain = await raw(shrinking, "/json_answer", "identity")
    assert headers["content-encoding"] == "br"
    assert int(headers["content-length"]) == len(body) < len(plain) / 5
    assert headers["vary"] == "Accept-Encoding"
    assert brotli.decompress(body) == plain


async def test_a_caller_without_brotli_gets_gzip_and_one_with_neither_gets_it_plain(
    shrinking: httpx.AsyncClient,
) -> None:
    headers, body = await raw(shrinking, "/big", "gzip")
    assert headers["content-encoding"] == "gzip"
    assert gzip.decompress(body).startswith(b"a line of a log")
    headers, body = await raw(shrinking, "/json_answer", "identity")
    assert "content-encoding" not in headers
    assert headers["vary"] == "Accept-Encoding"  # a cache must not hand this to everyone


@pytest.mark.parametrize("path", ["/small", "/picture", "/stream"])
async def test_what_is_not_worth_it_or_must_not_wait_is_left_alone(
    path: str, shrinking: httpx.AsyncClient
) -> None:
    headers, body = await raw(shrinking, path)
    assert "content-encoding" not in headers
    if path == "/stream":
        assert body.count(b"data: ") == 3
