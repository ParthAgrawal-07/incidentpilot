"""Contract of the Repo/Runbook MCP server: tool names, argument schemas and result shapes.

Pinned in tests/contracts/repo_runbook_tools.json. After an intended change, regenerate it
with ``UPDATE_CONTRACTS=1 uv run pytest tests/unit/test_repo_runbook_contract.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from mcp import Client

from tests.support.repo import make_repo_server

CONTRACT = Path(__file__).parents[1] / "contracts" / "repo_runbook_tools.json"
TOOLS = ["recent_commits", "search_code", "search_runbooks", "show_diff"]


async def _listed(root: Path) -> dict[str, Any]:
    async with Client(make_repo_server(root)) as client:
        tools = (await client.list_tools()).tools
    return {
        tool.name: {"input": tool.input_schema, "output": tool.output_schema}
        for tool in sorted(tools, key=lambda t: t.name)
    }


async def test_tools_match_the_pinned_contract(tmp_path: Path) -> None:
    listed = await _listed(tmp_path)
    if os.getenv("UPDATE_CONTRACTS"):
        CONTRACT.write_text(json.dumps(listed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert listed == json.loads(CONTRACT.read_text(encoding="utf-8"))


async def test_exactly_the_four_tools(tmp_path: Path) -> None:
    assert sorted(await _listed(tmp_path)) == TOOLS


async def test_every_result_item_is_citable(tmp_path: Path) -> None:
    for name, schema in (await _listed(tmp_path)).items():
        output = schema["output"]
        item_ref = output["properties"]["items"]["items"]["$ref"].split("/")[-1]
        item = output["$defs"][item_ref]
        assert {"citation_id", "observed_at", "summary"} <= set(item["required"]), name
        assert {"source", "query", "total"} <= set(output["required"]), name
