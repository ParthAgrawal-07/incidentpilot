"""McpToolPort: the ToolPort implementation that talks to MCP servers over stdio or HTTP.

It connects to every configured server, lists their tools, and routes each call to the server
that offers the tool. A tool error from a server becomes ToolCallError; a structured result
becomes a domain ToolResult whose items keep their citation ids (ADR-0012).
"""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, TextIO

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent
from pydantic import JsonValue, ValidationError

from incidentpilot.domain.tools import (
    ToolCallError,
    ToolItem,
    ToolResult,
    ToolSpec,
    UnknownToolError,
)

McpServerTarget = StdioServerParameters | str | MCPServer
"""A server to connect to: a child process (stdio), a Streamable HTTP URL, or (in tests) an
in-process server."""

_ITEM_FIELDS = frozenset({"citation_id", "observed_at", "summary"})


def stdio_server(module: str, env: Mapping[str, str] | None = None) -> StdioServerParameters:
    """Parameters to start ``python -m <module>`` as a child process with this interpreter.

    The child inherits this process's environment (so INCIDENTPILOT_* settings reach it),
    plus ``env``.
    """
    return StdioServerParameters(
        command=sys.executable, args=["-m", module], env={**os.environ, **(env or {})}
    )


def _usable(stream: TextIO | None) -> TextIO | None:
    """The stream if it is open and backed by a file descriptor, else None."""
    if stream is None or stream.closed:
        return None
    try:
        stream.fileno()
    except (OSError, ValueError):
        return None
    return stream


def _child_errlog(stack: AsyncExitStack) -> TextIO:
    """Where a child server's stderr goes: our stderr as it is now, else the original one,
    else nowhere. Hosts and test runners can swap sys.stderr for a stream they close."""
    usable = _usable(sys.stderr) or _usable(sys.__stderr__)
    return usable or stack.enter_context(open(os.devnull, "w", encoding="utf-8"))


def _error_text(result: CallToolResult) -> str:
    texts = [block.text for block in result.content if isinstance(block, TextContent)]
    return " ".join(texts) or "the tool reported an error"


def _single(group: BaseExceptionGroup[BaseException]) -> BaseException:
    """The one error inside nested single-member groups, or the group itself."""
    error: BaseException = group
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return error


def to_tool_result(tool: str, structured: Mapping[str, Any]) -> ToolResult:
    """Map a server's cited-result envelope to the domain's ToolResult."""
    items = []
    for raw in structured.get("items", []):
        data: dict[str, JsonValue] = {k: v for k, v in raw.items() if k not in _ITEM_FIELDS}
        items.append(
            ToolItem(
                citation_id=raw["citation_id"],
                observed_at=raw["observed_at"],
                summary=raw["summary"],
                data=data,
            )
        )
    return ToolResult(
        tool=tool,
        source=structured["source"],
        query=structured["query"],
        items=tuple(items),
        truncated=bool(structured.get("truncated", False)),
    )


class McpToolPort:
    """A ToolPort over one or more connected MCP clients. Build it with ``McpToolPort.connect``."""

    def __init__(self, routes: Mapping[str, Client], specs: Sequence[ToolSpec]) -> None:
        self._routes = dict(routes)
        self._specs = tuple(specs)

    @classmethod
    @asynccontextmanager
    async def connect(
        cls, targets: Sequence[McpServerTarget], *, timeout_s: float = 30.0
    ) -> AsyncIterator[McpToolPort]:
        """Connect to every target, list their tools, and close all connections on exit.

        Two servers offering the same tool name is a configuration error (ValueError).
        """
        try:
            async with AsyncExitStack() as stack:
                routes: dict[str, Client] = {}
                specs: list[ToolSpec] = []
                for target in targets:
                    server = (
                        stdio_client(target, errlog=_child_errlog(stack))
                        if isinstance(target, StdioServerParameters)
                        else target
                    )
                    client = await stack.enter_async_context(
                        Client(server, read_timeout_seconds=timeout_s)
                    )
                    listed = await client.list_tools()
                    for tool in listed.tools:
                        if tool.name in routes:
                            msg = f"two MCP servers offer the tool {tool.name!r}"
                            raise ValueError(msg)
                        routes[tool.name] = client
                        specs.append(
                            ToolSpec(
                                name=tool.name,
                                description=tool.description or "",
                                input_schema=dict(tool.input_schema),
                            )
                        )
                yield cls(routes, specs)
        except BaseExceptionGroup as group:
            # The MCP client runs in a task group, which wraps any error raised while it is
            # open (ours or the caller's). Hand a single error back unwrapped.
            raise _single(group) from None

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return self._specs

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        client = self._routes.get(tool)
        if client is None:
            raise UnknownToolError(tool)
        try:
            result = await client.call_tool(tool, dict(arguments))
        except Exception as exc:  # transport failures: the server died or timed out
            raise ToolCallError(tool, f"call failed: {type(exc).__name__}: {exc}") from exc
        if result.is_error:
            raise ToolCallError(tool, _error_text(result))
        if result.structured_content is None:
            raise ToolCallError(tool, "the server returned no structured result")
        try:
            return to_tool_result(tool, result.structured_content)
        except (KeyError, TypeError, ValidationError) as exc:
            raise ToolCallError(tool, f"unexpected result shape: {exc}") from exc
