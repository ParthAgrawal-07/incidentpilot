"""Structured logs, request spans and the duration histogram behind the p95 (ADR-0053)."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from opentelemetry.trace import SpanKind

from incidentpilot.adapters.json_logs import JsonFormatter, setup_logging
from incidentpilot.api import create_app
from incidentpilot.config import Environment, Settings
from incidentpilot.orchestrator.tracing import current_run_id, run_span, tracer, working_on
from tests.unit import test_api
from tests.unit.test_tracing import spans

__all__ = ["spans"]


@pytest.fixture
def lines() -> Iterator[io.StringIO]:
    """This process's logging as a service sets it up, put back afterwards."""
    root, httpx_log = logging.getLogger(), logging.getLogger("httpx")
    before = root.handlers[:], root.level, httpx_log.level
    root.handlers = []
    stream = io.StringIO()
    setup_logging("incidentpilot-test", level="info", as_json=True, stream=stream)
    try:
        yield stream
    finally:
        root.handlers, root.level = before[0], before[1]
        httpx_log.setLevel(before[2])


def read(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


# ---------- log lines ----------


def test_a_line_is_one_json_object_with_its_run_and_trace(lines: io.StringIO, spans: Any) -> None:
    run_id = uuid4()
    log = logging.getLogger("incidentpilot.somewhere")
    log.info("started %s\nand more", "it", extra={"steps": 3})
    with run_span(run_id, "step logs"):
        log.warning("inside")

    first, second = read(lines)
    assert first["message"] == "started it\nand more"
    assert first["level"] == "info"
    assert first["service"] == "incidentpilot-test"
    assert first["logger"] == "incidentpilot.somewhere"
    assert first["steps"] == 3
    assert "run_id" not in first
    assert "trace_id" not in first
    assert second["run_id"] == str(run_id)
    assert second["trace_id"] == run_id.hex  # the same id as in Jaeger
    assert len(second["span_id"]) == 16


def test_an_exception_stays_on_its_line(lines: io.StringIO) -> None:
    try:
        raise ValueError("no such thing")
    except ValueError:
        logging.getLogger("x").exception("it failed")

    (line,) = read(lines)
    assert line["level"] == "error"
    assert "ValueError: no such thing" in line["exception"]


def test_debug_lines_and_httpx_addresses_are_left_out(lines: io.StringIO) -> None:
    logging.getLogger("x").debug("noise")
    logging.getLogger("httpx").info("HTTP Request: GET https://example.org/?token=secret")
    assert read(lines) == []


def test_a_value_json_cannot_hold_is_written_as_text() -> None:
    record = logging.makeLogRecord({"msg": "hi", "levelname": "INFO", "who": UUID(int=1)})
    assert json.loads(JsonFormatter("s").format(record))["who"] == str(UUID(int=1))


def test_the_run_of_a_task_is_known_only_while_it_is_worked() -> None:
    run_id = uuid4()
    with working_on(run_id):
        assert current_run_id() == run_id
    assert current_run_id() is None


@pytest.mark.parametrize(
    ("environment", "chosen", "expected"),
    [
        (Environment.LOCAL, None, False),
        (Environment.PRODUCTION, None, True),
        (Environment.LOCAL, True, True),
        (Environment.PRODUCTION, False, False),
    ],
)
def test_production_logs_are_json_unless_told_otherwise(
    environment: Environment, chosen: bool | None, expected: bool
) -> None:
    settings = Settings(environment=environment, log_json=chosen, _env_file=None)
    assert settings.json_logs() is expected


def test_the_log_level_takes_any_case_and_refuses_nonsense() -> None:
    assert Settings.model_validate({"log_level": "debug"}).log_level == "DEBUG"
    with pytest.raises(ValueError, match="log_level"):
        Settings.model_validate({"log_level": "loud"})


# ---------- requests ----------


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(test_api.Env().service)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def counts(metrics: str) -> dict[str, float]:
    prefix = "incidentpilot_http_request_duration_seconds_count"
    found = [line for line in metrics.splitlines() if line.startswith(prefix)]
    return {
        line[len(prefix) :].rpartition(" ")[0]: float(line.rpartition(" ")[2]) for line in found
    }


async def test_durations_are_counted_by_route_and_never_by_run(client: httpx.AsyncClient) -> None:
    body = {"alert": test_api.ALERT}
    run_id = (await client.post("/v1/runs", json=body, headers=test_api.key())).json()["id"]
    await client.get(f"/v1/runs/{run_id}")
    await client.get(f"/v1/runs/{uuid4()}")
    await client.get("/wp-admin/setup.php")
    await client.get("/healthz")

    metrics = (await client.get("/metrics")).text

    assert counts(metrics) == {
        '{method="POST",route="/v1/runs",status="202"}': 1,
        '{method="GET",route="/v1/runs/{run_id}",status="200"}': 1,
        '{method="GET",route="/v1/runs/{run_id}",status="404"}': 1,
        '{method="GET",route="unmatched",status="404"}': 1,
    }
    assert run_id not in metrics
    assert "incidentpilot_cache_requests_total" in metrics
    assert 'le="1.0"' in metrics


async def test_a_request_is_one_span_and_one_line(
    client: httpx.AsyncClient, spans: Any, lines: io.StringIO
) -> None:
    await client.get(f"/v1/runs/{uuid4()}?token=secret", headers={"X-Demo-Visitor": "203.0.113.9"})
    await client.get("/healthz")

    (span,) = [s for s in spans.get_finished_spans() if s.kind is SpanKind.SERVER]
    assert span.name == "GET /v1/runs/{run_id}"
    assert span.attributes["http.response.status_code"] == 404
    (line,) = [entry for entry in read(lines) if entry["logger"] == "incidentpilot.request"]
    assert line["route"] == "/v1/runs/{run_id}"
    assert line["status"] == 404
    assert line["duration_ms"] >= 0
    assert line["trace_id"] == f"{span.context.trace_id:032x}"
    assert "secret" not in lines.getvalue()
    assert "203.0.113.9" not in lines.getvalue()


async def test_a_crash_counts_as_a_500() -> None:
    env = test_api.Env()

    async def broken(_: UUID) -> None:
        raise RuntimeError("the store is gone")

    env.store.load_run = broken  # type: ignore[assignment,method-assign]
    transport = httpx.ASGITransport(app=create_app(env.service), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        await c.get(f"/v1/runs/{uuid4()}")
        metrics = (await c.get("/metrics")).text
    assert '{method="GET",route="/v1/runs/{run_id}",status="500"}' in counts(metrics)


async def test_the_live_stream_does_not_count_as_a_slow_request(client: httpx.AsyncClient) -> None:
    body = {"alert": test_api.ALERT}
    run_id = (await client.post("/v1/runs", json=body, headers=test_api.key())).json()["id"]
    assert (await client.get(f"/v1/runs/{run_id}/events")).status_code == 503  # keeps no events
    metrics = (await client.get("/metrics")).text
    assert not any("events" in series for series in counts(metrics))


def test_the_tracer_is_quiet_without_a_collector() -> None:
    with tracer().start_as_current_span("x") as span:
        assert not span.is_recording()
