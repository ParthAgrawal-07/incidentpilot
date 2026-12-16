"""A scripted ToolPort for agent and API tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from pydantic import JsonValue

from incidentpilot.domain.tools import ToolCallError, ToolResult, ToolSpec

Answer = ToolResult | ToolCallError | Callable[[Mapping[str, JsonValue]], ToolResult]


class FakeTools:
    """A ToolPort that answers each tool from a script and records every call."""

    def __init__(self, answers: Mapping[str, Answer] | None = None) -> None:
        self.answers: dict[str, Answer] = dict(answers or {})
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return tuple(ToolSpec(name=name) for name in self.answers)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        self.calls.append((tool, dict(arguments)))
        answer = self.answers.get(tool)
        if answer is None:
            raise ToolCallError(tool, "not scripted")
        if isinstance(answer, ToolCallError):
            raise answer
        if isinstance(answer, ToolResult):
            return answer
        return answer(arguments)

    def tools_called(self) -> list[str]:
        return [tool for tool, _ in self.calls]
