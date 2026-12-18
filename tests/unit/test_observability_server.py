"""The Observability MCP server, called through a real MCP client against recorded responses."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from mcp import Client

from tests.support.observability import FakeBackends, fixture, make_server, mock_http

END = datetime(2026, 12, 15, 20, 22, tzinfo=UTC)
START = END - timedelta(minutes=5)
RANGE = {"start": START.isoformat(), "end": END.isoformat()}


@pytest.fixture
def fake() -> FakeBackends:
    return FakeBackends()


@pytest.fixture
async def http(fake: FakeBackends) -> AsyncIterator[httpx.AsyncClient]:
    async with mock_http(fake) as client:
        yield client


async def call(server: Any, tool: str, args: dict[str, Any]) -> Any:
    async with Client(server) as client:
        return await client.call_tool(tool, args)


async def structured(server: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await call(server, tool, args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return dict(result.structured_content)


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def error_text(result: Any) -> str:
    assert result.is_error
    return " ".join(block.text for block in result.content)


class TestQueryMetrics:
    async def test_one_cited_item_per_series(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        out = await structured(make_server(fake, http), "query_metrics", {"promql": "up", **RANGE})
        assert out["source"] == "prometheus"
        assert out["query"] == "up"
        assert [s["labels"] for s in out["items"]] == [
            {"service": "gateway"},
            {"service": "orders"},
            {"service": "payments"},
        ]
        assert all(s["citation_id"].startswith("metric:") for s in out["items"])
        assert len({s["citation_id"] for s in out["items"]}) == 3
        assert out["total"] == 3
        assert out["truncated"] is False

    async def test_statistics_and_summary(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        out = await structured(make_server(fake, http), "query_metrics", {"promql": "up", **RANGE})
        raw = fixture("prometheus_query_range.json")["data"]["result"][2]["values"]
        values = [float(v) for _, v in raw]
        payments = out["items"][2]
        assert payments["last"] == pytest.approx(values[-1])
        assert payments["max"] == pytest.approx(max(values))
        assert payments["min"] == pytest.approx(min(values))
        assert payments["mean"] == pytest.approx(sum(values) / len(values))
        assert payments["point_count"] == len(values)
        assert payments["summary"].startswith('{service="payments"}: last ')
        assert at(payments["observed_at"]) == datetime.fromtimestamp(raw[-1][0], UTC)

    async def test_sends_the_query_range_and_step(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        args = {"promql": "rate(x[1m])", **RANGE, "step_s": 30}
        await structured(make_server(fake, http), "query_metrics", args)
        params = fake.requests[0].url.params
        assert params["query"] == "rate(x[1m])"
        assert params["start"] == f"{START.timestamp():.3f}"
        assert params["end"] == f"{END.timestamp():.3f}"
        assert params["step"] == "30"

    async def test_step_is_raised_to_the_minimum(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        server = make_server(fake, http, min_step_s=5)
        out = await structured(server, "query_metrics", {"promql": "up", **RANGE, "step_s": 0.5})
        assert out["step_s"] == 5
        assert fake.requests[0].url.params["step"] == "5"

    async def test_caps_series_and_points(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        server = make_server(fake, http, max_series=2, max_points=3)
        out = await structured(server, "query_metrics", {"promql": "up", **RANGE})
        assert len(out["items"]) == 2
        assert out["total"] == 3
        assert out["truncated"] is True
        assert all(len(s["points"]) == 3 for s in out["items"])

    async def test_points_alone_mark_truncation(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        out = await structured(
            make_server(fake, http, max_points=2), "query_metrics", {"promql": "up", **RANGE}
        )
        assert len(out["items"]) == 3
        assert out["truncated"] is True

    async def test_nan_and_inf_become_null(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.prometheus = {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [{"metric": {}, "values": [[1, "NaN"], [2, "+Inf"], [3, "2"]]}],
            },
        }
        out = await structured(make_server(fake, http), "query_metrics", {"promql": "x", **RANGE})
        series = out["items"][0]
        assert [p["value"] for p in series["points"]] == [None, None, 2.0]
        assert (series["min"], series["max"], series["last"]) == (2.0, 2.0, 2.0)

    async def test_empty_series_has_no_statistics(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.prometheus = {
            "status": "success",
            "data": {"resultType": "matrix", "result": [{"metric": {"a": "b"}, "values": []}]},
        }
        out = await structured(make_server(fake, http), "query_metrics", {"promql": "x", **RANGE})
        series = out["items"][0]
        assert series["last"] is None
        assert series["mean"] is None
        assert series["summary"] == '{a="b"}: no values over 0 points'
        assert at(series["observed_at"]) == END

    async def test_same_question_same_ids_and_new_range_new_ids(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        server = make_server(fake, http)
        first = await structured(server, "query_metrics", {"promql": "up", **RANGE})
        again = await structured(server, "query_metrics", {"promql": "up", **RANGE})
        later = {"start": (START + timedelta(minutes=1)).isoformat(), "end": END.isoformat()}
        moved = await structured(server, "query_metrics", {"promql": "up", **later})
        ids = [s["citation_id"] for s in first["items"]]
        assert ids == [s["citation_id"] for s in again["items"]]
        assert set(ids).isdisjoint(s["citation_id"] for s in moved["items"])

    async def test_backend_error_is_a_tool_error(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.prometheus = fixture("prometheus_bad_step.json")
        fake.status = 400
        result = await call(make_server(fake, http), "query_metrics", {"promql": "up", **RANGE})
        assert "prometheus rejected the query (HTTP 400): invalid parameter" in error_text(result)

    async def test_scalar_result_is_refused(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.prometheus = {"status": "success", "data": {"resultType": "scalar", "result": []}}
        result = await call(make_server(fake, http), "query_metrics", {"promql": "1", **RANGE})
        assert "instead of a matrix" in error_text(result)


class TestSearchLogs:
    async def test_cited_lines_newest_first(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        args = {"logql": '{service="payments"} |= "unhandled error"', **RANGE, "limit": 10}
        out = await structured(make_server(fake, http), "search_logs", args)
        lines = out["items"]
        assert len(lines) == 6
        assert out["truncated"] is False
        times = [at(line["observed_at"]) for line in lines]
        assert times == sorted(times, reverse=True)
        assert all(line["citation_id"].startswith("log:") for line in lines)
        assert len({line["citation_id"] for line in lines}) == 6
        assert all("unhandled error" in line["line"] for line in lines)
        assert all(line["level"] == "error" for line in lines)
        assert lines[0]["summary"].startswith("payments: {")

    async def test_asks_loki_for_one_more_line_than_the_limit(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        args = {"logql": "{a=1}", **RANGE, "limit": 4}
        out = await structured(make_server(fake, http), "search_logs", args)
        params = fake.requests[0].url.params
        assert params["limit"] == "5"
        assert params["direction"] == "backward"
        assert params["start"] == str(int(START.timestamp() * 1_000_000_000))
        assert len(out["items"]) == 4
        assert out["total"] == 6
        assert out["truncated"] is True

    async def test_limit_is_capped(self, fake: FakeBackends, http: httpx.AsyncClient) -> None:
        server = make_server(fake, http, max_log_lines=2)
        out = await structured(server, "search_logs", {"logql": "{a=1}", **RANGE, "limit": 500})
        assert fake.requests[0].url.params["limit"] == "3"
        assert len(out["items"]) == 2

    async def test_long_lines_are_clipped(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        server = make_server(fake, http, max_line_chars=40)
        out = await structured(server, "search_logs", {"logql": "{a=1}", **RANGE})
        assert all(len(line["line"]) == 40 for line in out["items"])
        assert all(line["line"].endswith("…") for line in out["items"])
        assert out["truncated"] is True

    async def test_ids_ignore_clipping_and_are_stable(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        full = await structured(make_server(fake, http), "search_logs", {"logql": "{a=1}", **RANGE})
        short = await structured(
            make_server(fake, http, max_line_chars=40), "search_logs", {"logql": "{a=1}", **RANGE}
        )
        assert [x["citation_id"] for x in full["items"]] == [
            x["citation_id"] for x in short["items"]
        ]

    async def test_metric_queries_are_refused(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.loki = {"status": "success", "data": {"resultType": "matrix", "result": []}}
        args = {"logql": 'sum(rate({service="x"}[1m]))', **RANGE}
        result = await call(make_server(fake, http), "search_logs", args)
        assert "needs a log query" in error_text(result)

    async def test_no_matches(self, fake: FakeBackends, http: httpx.AsyncClient) -> None:
        fake.loki = {"status": "success", "data": {"resultType": "streams", "result": []}}
        out = await structured(make_server(fake, http), "search_logs", {"logql": "{a=1}", **RANGE})
        assert out["items"] == []
        assert out["total"] == 0
        assert out["truncated"] is False


class TestListAlerts:
    async def test_cited_alerts_newest_first(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        out = await structured(make_server(fake, http), "list_alerts", {})
        alerts = out["items"]
        assert {(a["name"], a["service"]) for a in alerts} == {
            ("HighErrorRate", "payments"),
            ("HighErrorRate", "gateway"),
            ("HighErrorRate", "orders"),
        }
        assert all(a["citation_id"].startswith("alert:") for a in alerts)
        assert all(a["severity"] == "critical" and a["state"] == "active" for a in alerts)
        starts = [at(a["starts_at"]) for a in alerts]
        assert starts == sorted(starts, reverse=True)
        payments = next(a for a in alerts if a["service"] == "payments")
        assert payments["summary"].startswith("HighErrorRate (critical): payments 5xx rate is")
        params = fake.requests[0].url.params
        assert (params["active"], params["silenced"], params["inhibited"]) == (
            "true",
            "false",
            "false",
        )

    async def test_capped(self, fake: FakeBackends, http: httpx.AsyncClient) -> None:
        out = await structured(make_server(fake, http, max_alerts=1), "list_alerts", {})
        assert len(out["items"]) == 1
        assert out["total"] == 3
        assert out["truncated"] is True

    async def test_alert_without_annotations_uses_its_name(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.alerts = [
            {
                "labels": {"alertname": "ServiceDown"},
                "startsAt": "2026-12-15T20:00:00Z",
                "fingerprint": "abc",
            }
        ]
        out = await structured(make_server(fake, http), "list_alerts", {})
        alert = out["items"][0]
        assert alert["summary"] == "ServiceDown (unknown): ServiceDown"
        assert alert["service"] is None
        assert alert["state"] == "active"

    async def test_non_list_answer_is_an_error(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.alerts = {"unexpected": True}
        result = await call(make_server(fake, http), "list_alerts", {})
        assert "something other than a list" in error_text(result)


class TestFailures:
    @pytest.mark.parametrize(
        ("start", "end", "message"),
        [
            (END, START, "end must be after start"),
            (START, START, "end must be after start"),
            (END - timedelta(hours=25), END, "longer than"),
        ],
    )
    async def test_bad_ranges(
        self,
        fake: FakeBackends,
        http: httpx.AsyncClient,
        start: datetime,
        end: datetime,
        message: str,
    ) -> None:
        args = {"start": start.isoformat(), "end": end.isoformat()}
        for tool, extra in (("query_metrics", {"promql": "up"}), ("search_logs", {"logql": "{}"})):
            result = await call(make_server(fake, http), tool, {**extra, **args})
            assert message in error_text(result)
        assert fake.requests == []

    async def test_range_needs_a_timezone(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        args = {"promql": "up", "start": "2026-12-15T20:00:00", "end": "2026-12-15T20:05:00"}
        result = await call(make_server(fake, http), "query_metrics", args)
        assert "must include a timezone" in error_text(result)

    async def test_unreachable_backend(self, fake: FakeBackends, http: httpx.AsyncClient) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        fake.fail_with = refuse
        for tool, args in (
            ("query_metrics", {"promql": "up", **RANGE}),
            ("search_logs", {"logql": "{a=1}", **RANGE}),
            ("list_alerts", {}),
        ):
            result = await call(make_server(fake, http), tool, args)
            assert "is unreachable: ConnectError" in error_text(result)

    async def test_body_that_is_not_json(self, fake: FakeBackends, http: httpx.AsyncClient) -> None:
        fake.fail_with = lambda _: httpx.Response(502, text="<html>bad gateway</html>")
        result = await call(make_server(fake, http), "list_alerts", {})
        assert "HTTP 502 with a body that is not JSON" in error_text(result)

    async def test_error_status_without_detail(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        fake.fail_with = lambda _: httpx.Response(503, json=["down"])
        result = await call(make_server(fake, http), "list_alerts", {})
        assert error_text(result).endswith("alertmanager rejected the query (HTTP 503)")


# ---- excerpts for the model: metric trends and log context (IP-33) -------------------------------


def ns(when: datetime) -> str:
    return str(int(when.timestamp()) * 1_000_000_000)


def streams(service: str, *lines: tuple[datetime, str], level: str = "info") -> dict[str, Any]:
    stream = {"service": service, "level": level}
    values = [[ns(t), text] for t, text in lines]
    return {
        "status": "success",
        "data": {"resultType": "streams", "result": [{"stream": stream, "values": values}]},
    }


class TestMetricTrend:
    def test_before_at_start_and_peak_with_times(self) -> None:
        from incidentpilot.mcp_servers.observability.schemas import MetricPoint
        from incidentpilot.mcp_servers.observability.server import metric_trend

        t = END - timedelta(minutes=3)
        points = [
            MetricPoint(at=t - timedelta(seconds=30), value=0.01),
            MetricPoint(at=t - timedelta(seconds=15), value=None),
            MetricPoint(at=t, value=0.2),
            MetricPoint(at=t + timedelta(seconds=15), value=0.9),
            MetricPoint(at=t + timedelta(seconds=30), value=0.5),
        ]
        assert metric_trend(points, t) == (
            "Trend around 20:19:00Z: before 0.01 at 20:18:30Z; at start 0.2 at 20:19:00Z; "
            "peak 0.9 at 20:19:15Z"
        )

    def test_partial_and_empty_series(self) -> None:
        from incidentpilot.mcp_servers.observability.schemas import MetricPoint
        from incidentpilot.mcp_servers.observability.server import metric_trend

        early = [MetricPoint(at=START, value=1.0)]
        assert metric_trend(early, END) == "Trend around 20:22:00Z: before 1 at 20:17:00Z"
        assert metric_trend([MetricPoint(at=START, value=None)], END) is None
        assert metric_trend([], END) is None

    async def test_around_adds_the_trend_to_every_series(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        around = datetime.fromtimestamp(1797365962, UTC)
        args = {"promql": "up", **RANGE, "around": around.isoformat()}
        out = await structured(make_server(fake, http), "query_metrics", args)
        assert all(s["text"].startswith("Trend around ") for s in out["items"])
        plain = await structured(
            make_server(fake, http), "query_metrics", {"promql": "up", **RANGE}
        )
        assert all(s["text"] is None for s in plain["items"])


class TestLogContext:
    MATCH = END - timedelta(minutes=1)

    def route(self, fake: FakeBackends, context: dict[str, Any] | None) -> None:
        matched = streams(
            "payments",
            (self.MATCH, "ERROR db timeout"),
            (self.MATCH - timedelta(minutes=2), "ERROR older"),
            level="error",
        )

        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.params["query"] == '{service="payments"}':
                if context is None:
                    return httpx.Response(503, text="loki down")
                return httpx.Response(200, json=context)
            return httpx.Response(200, json=matched)

        fake.fail_with = handle

    async def test_a_match_carries_the_lines_its_service_logged_just_before_it(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        before = streams(
            "payments",
            (self.MATCH, "ERROR db timeout"),
            (self.MATCH - timedelta(seconds=2), "pool exhausted, waiting"),
            (self.MATCH - timedelta(seconds=5), "GET /pay 200"),
        )
        self.route(fake, before)
        args = {"logql": "{a=1}", **RANGE, "context": 2}
        out = await structured(make_server(fake, http), "search_logs", args)

        assert out["items"][0]["text"] == (
            "20:20:55Z GET /pay 200\n20:20:58Z pool exhausted, waiting\n20:21:00Z ERROR db timeout"
        )
        ask = fake.requests[1].url.params
        assert ask["limit"] == "3"
        assert ask["start"] == ns(self.MATCH - timedelta(seconds=60))

    async def test_context_is_capped_and_only_for_the_newest_matches(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        self.route(fake, streams("payments", (self.MATCH, "ERROR db timeout")))
        server = make_server(fake, http, max_context_lines=1, max_context_items=1)
        out = await structured(server, "search_logs", {"logql": "{a=1}", **RANGE, "context": 9})
        assert out["items"][0]["text"] is not None
        assert out["items"][1]["text"] is None
        assert [r.url.params["limit"] for r in fake.requests[1:]] == ["2"]

    async def test_a_failed_context_query_leaves_the_line_without_it(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        self.route(fake, None)
        args = {"logql": "{a=1}", **RANGE, "context": 2}
        out = await structured(make_server(fake, http), "search_logs", args)
        assert [item["text"] for item in out["items"]] == [None, None]

    async def test_a_line_missed_by_the_window_query_is_still_shown(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        self.route(fake, streams("payments", (self.MATCH - timedelta(seconds=1), "just before")))
        args = {"logql": "{a=1}", **RANGE, "context": 1}
        out = await structured(make_server(fake, http), "search_logs", args)
        assert out["items"][0]["text"].splitlines() == [
            "20:20:59Z just before",
            "20:21:00Z ERROR db timeout",
        ]

    async def test_without_context_nothing_more_is_asked(
        self, fake: FakeBackends, http: httpx.AsyncClient
    ) -> None:
        self.route(fake, streams("payments"))
        out = await structured(make_server(fake, http), "search_logs", {"logql": "{a=1}", **RANGE})
        assert len(fake.requests) == 1
        assert all(item["text"] is None for item in out["items"])
