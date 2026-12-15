"""Contract of the Observability MCP server: tool names, argument schemas and result shapes.

The schemas are pinned in tests/contracts/observability_tools.json. A change that breaks an
agent's calls fails here first. After an intended change, regenerate the file with
``UPDATE_CONTRACTS=1 uv run pytest tests/unit/test_observability_contract.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
from mcp import Client

from tests.support.observability import FakeBackends, make_server

CONTRACT = Path(__file__).parents[1] / "contracts" / "observability_tools.json"


async def _listed() -> dict[str, Any]:
    fake = FakeBackends()
    async with httpx.AsyncClient() as http, Client(make_server(fake, http)) as client:
        tools = (await client.list_tools()).tools
    return {
        tool.name: {"input": tool.input_schema, "output": tool.output_schema}
        for tool in sorted(tools, key=lambda t: t.name)
    }


async def test_tools_match_the_pinned_contract() -> None:
    listed = await _listed()
    if os.getenv("UPDATE_CONTRACTS"):
        CONTRACT.parent.mkdir(exist_ok=True)
        CONTRACT.write_text(json.dumps(listed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert listed == json.loads(CONTRACT.read_text(encoding="utf-8"))


async def test_exactly_the_three_tools() -> None:
    assert sorted(await _listed()) == ["list_alerts", "query_metrics", "search_logs"]


async def test_every_result_item_is_citable() -> None:
    for name, schema in (await _listed()).items():
        output = schema["output"]
        item_ref = output["properties"]["items"]["items"]["$ref"].split("/")[-1]
        item = output["$defs"][item_ref]
        assert {"citation_id", "observed_at", "summary"} <= set(item["required"]), name
        assert {"source", "query", "total"} <= set(output["required"]), name
        assert "truncated" in output["properties"], name


async def test_required_arguments() -> None:
    listed = await _listed()
    assert sorted(listed["query_metrics"]["input"]["required"]) == ["end", "promql", "start"]
    assert sorted(listed["search_logs"]["input"]["required"]) == ["end", "logql", "start"]
    assert listed["list_alerts"]["input"].get("required", []) == []
