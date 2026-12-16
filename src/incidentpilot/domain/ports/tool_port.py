"""Port: the tools agents use to gather evidence (Prometheus, Loki, Git, runbooks, ...)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from pydantic import JsonValue

from incidentpilot.domain.tools import ToolResult, ToolSpec


class ToolPort(Protocol):
    """Call a tool by name. The MCP adapter routes each name to the server that offers it.

    Raises ToolCallError (UnknownToolError for a name no server offers) when the call fails;
    never returns a partial result silently (``ToolResult.truncated`` marks capped results).
    """

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        """Every tool this port can call."""
        ...

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        """Call one tool with JSON arguments and return its citable items."""
        ...
