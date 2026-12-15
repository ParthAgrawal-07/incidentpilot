"""McpToolPort: the ToolPort adapter over MCP clients (ADR-0012)."""

from __future__ import annotations

import asyncio
import inspect
import io
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import mcp.client.stdio
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from incidentpilot.adapters.mcp import McpToolPort, stdio_server, to_tool_result
from incidentpilot.domain.ports import ToolPort
from incidentpilot.domain.tools import ToolCallError, UnknownToolError
from tests.support.observability import FakeBackends, make_server, mock_http
from tests.support.repo import build_demo_repo, make_repo_server

END = datetime(2026, 12, 15, 20, 22, tzinfo=UTC)
RANGE = {"start": (END - timedelta(minutes=5)).isoformat(), "end": END.isoformat()}


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with mock_http(FakeBackends()) as client:
        yield client


def odd_server() -> MCPServer:
    """A server whose tools break the cited-result contract in different ways."""
    server = MCPServer("odd")

    @server.tool()
    def plain_text() -> str:
        return "no envelope here"

    @server.tool(structured_output=False)
    def unstructured() -> str:
        return "text only"

    @server.tool()
    def refuses() -> str:
        raise ToolError("not today")

    @server.tool()
    async def slow() -> str:
        await asyncio.sleep(5)
        return "late"

    return server


async def test_is_a_tool_port(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        typed: ToolPort = port
        assert await typed.list_tools()


async def test_lists_the_tools_with_argument_schemas(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        specs = {spec.name: spec for spec in await port.list_tools()}
    assert sorted(specs) == ["list_alerts", "query_metrics", "search_logs"]
    assert "promql" in specs["query_metrics"].input_schema["properties"]  # type: ignore[operator]
    assert specs["search_logs"].description


async def test_call_returns_cited_domain_results(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        result = await port.call("query_metrics", {"promql": "up", **RANGE})
    assert result.tool == "query_metrics"
    assert result.source == "prometheus"
    assert result.query == "up"
    assert len(result.items) == 3
    assert all(item.citation_id.startswith("metric:") for item in result.items)
    assert result.items[0].data["labels"] == {"service": "gateway"}
    assert "citation_id" not in result.items[0].data
    evidence = result.evidence()
    assert {e.id for e in evidence} == result.citation_ids()


async def test_tool_errors_become_tool_call_errors(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        with pytest.raises(ToolCallError, match="end must be after start"):
            await port.call(
                "query_metrics", {"promql": "up", "start": RANGE["end"], "end": RANGE["start"]}
            )


async def test_bad_arguments_become_tool_call_errors(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        with pytest.raises(ToolCallError) as caught:
            await port.call("query_metrics", {"promql": "up"})
    assert caught.value.tool == "query_metrics"


async def test_unknown_tool(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        with pytest.raises(UnknownToolError, match="no connected tool server"):
            await port.call("delete_everything", {})


async def test_two_servers_with_one_tool_name_is_a_config_error(
    http: httpx.AsyncClient,
) -> None:
    servers = [make_server(FakeBackends(), http), make_server(FakeBackends(), http)]
    with pytest.raises(ValueError, match="two MCP servers offer the tool"):
        async with McpToolPort.connect(servers):
            pass


async def test_routes_calls_across_servers(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http), odd_server()]) as port:
        names = {spec.name for spec in await port.list_tools()}
        assert {"list_alerts", "plain_text"} <= names
        alerts = await port.call("list_alerts", {})
    assert alerts.source == "alertmanager"


async def test_a_callers_error_comes_back_unwrapped(http: httpx.AsyncClient) -> None:
    with pytest.raises(KeyError, match="mine"):
        async with McpToolPort.connect([make_server(FakeBackends(), http)]):
            raise KeyError("mine")


async def test_concurrent_calls_share_one_connection(http: httpx.AsyncClient) -> None:
    async with McpToolPort.connect([make_server(FakeBackends(), http)]) as port:
        results = await asyncio.gather(
            port.call("list_alerts", {}),
            port.call("query_metrics", {"promql": "up", **RANGE}),
            port.call("search_logs", {"logql": "{a=1}", **RANGE}),
        )
    assert [r.source for r in results] == ["alertmanager", "prometheus", "loki"]


@pytest.mark.parametrize(
    ("tool", "message"),
    [
        ("plain_text", "unexpected result shape"),
        ("unstructured", "no structured result"),
        ("refuses", "not today"),
    ],
)
async def test_results_outside_the_contract_are_errors(tool: str, message: str) -> None:
    async with McpToolPort.connect([odd_server()]) as port:
        with pytest.raises(ToolCallError, match=message):
            await port.call(tool, {})


async def test_a_timeout_is_a_tool_call_error() -> None:
    async with McpToolPort.connect([odd_server()], timeout_s=0.2) as port:
        with pytest.raises(ToolCallError, match="call failed"):
            await port.call("slow", {})


def test_to_tool_result_keeps_extra_fields_as_data() -> None:
    result = to_tool_result(
        "t",
        {
            "source": "s",
            "query": "q",
            "truncated": True,
            "items": [
                {
                    "citation_id": "x:1",
                    "observed_at": "2026-12-15T20:00:00Z",
                    "summary": "one",
                    "line": "hello",
                }
            ],
        },
    )
    assert result.truncated is True
    assert result.items[0].data == {"line": "hello"}
    assert result.items[0].observed_at == datetime(2026, 12, 15, 20, tzinfo=UTC)


async def test_stdio_server_process_reports_unreachable_backends() -> None:
    """The real entry point, started as a child process, speaks MCP over stdio."""
    dead = "http://127.0.0.1:9"
    target = stdio_server(
        "incidentpilot.mcp_servers.observability",
        {
            "INCIDENTPILOT_OBS_PROMETHEUS_URL": dead,
            "INCIDENTPILOT_OBS_LOKI_URL": dead,
            "INCIDENTPILOT_OBS_ALERTMANAGER_URL": dead,
            "INCIDENTPILOT_OBS_TIMEOUT_S": "2",
        },
    )
    async with McpToolPort.connect([target]) as port:
        assert len(await port.list_tools()) == 3
        with pytest.raises(ToolCallError, match="alertmanager is unreachable"):
            await port.call("list_alerts", {})


async def test_both_tool_servers_side_by_side(http: httpx.AsyncClient, tmp_path: Path) -> None:
    """The two servers agents use offer seven distinct tools and route independently."""
    demo = build_demo_repo(tmp_path)
    servers = [make_server(FakeBackends(), http), make_repo_server(demo.root)]
    async with McpToolPort.connect(servers) as port:
        assert len(await port.list_tools()) == 7
        commits = await port.call(
            "recent_commits", {"service": "payments", "since": "2026-12-14T00:00:00Z"}
        )
        runbooks = await port.call("search_runbooks", {"query": "ServiceDown"})
    assert commits.citation_ids() == {
        f"commit:{sha}" for sha in (demo.shas["initial"], demo.shas["fee"], demo.shas["shared"])
    }
    assert runbooks.items[0].citation_id == "runbook:service-down#symptoms"


async def test_repo_server_as_a_child_process(tmp_path: Path) -> None:
    demo = build_demo_repo(tmp_path)
    target = stdio_server(
        "incidentpilot.mcp_servers.repo_runbook", {"INCIDENTPILOT_REPO_ROOT": str(demo.root)}
    )
    async with McpToolPort.connect([target]) as port:
        diff = await port.call("show_diff", {"commit": demo.shas["fee"]})
    assert diff.source == "git"
    assert diff.items[0].data["path"] == "demo/services/payments.py"


async def test_stdio_child_starts_when_stderr_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test runners and hosts can swap sys.stderr for a stream they later close.

    The MCP SDK binds its default child stderr when it is imported, so close that one too:
    this is what happens under mutmut.
    """
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    monkeypatch.setattr(inspect.unwrap(mcp.client.stdio.stdio_client), "__defaults__", (closed,))
    target = stdio_server(
        "incidentpilot.mcp_servers.observability",
        {"INCIDENTPILOT_OBS_TIMEOUT_S": "2"},
    )
    async with McpToolPort.connect([target]) as port:
        assert len(await port.list_tools()) == 3
