"""Tool calls as the domain sees them: what an agent asked a tool and what came back.

Agents gather evidence only through tools (FR-3). A tool answers with items that each carry a
stable *citation id*, so a finding can point at the exact log line, metric series, alert,
commit, code range or runbook section it rests on. Results are capped by the tool; ``truncated``
says when something was left out, so an agent never mistakes a partial answer for the whole.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from incidentpilot.domain.findings import Evidence


class ToolSpec(BaseModel):
    """A tool a ToolPort can call, with the JSON Schema of its arguments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    description: str = ""
    input_schema: dict[str, JsonValue] = Field(default_factory=dict)


class ToolItem(BaseModel):
    """One citable observation, e.g. one log line or one metric series."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    citation_id: str = Field(min_length=1, description="Stable id to cite, e.g. log:3f9c...")
    observed_at: datetime
    summary: str = Field(min_length=1, description="Short text an agent or a person can read.")
    data: dict[str, JsonValue] = Field(default_factory=dict, description="Tool-specific fields.")


class ToolResult(BaseModel):
    """Everything one tool call returned."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str = Field(min_length=1)
    source: str = Field(min_length=1, description="System behind the tool, e.g. prometheus.")
    query: str = Field(min_length=1, description="What was asked, so it can be replayed.")
    items: tuple[ToolItem, ...] = ()
    truncated: bool = Field(default=False, description="True when the tool capped the result.")

    def citation_ids(self) -> frozenset[str]:
        return frozenset(item.citation_id for item in self.items)

    def evidence(self) -> tuple[Evidence, ...]:
        """One Evidence per item, carrying the item's citation id."""
        return tuple(
            Evidence(
                id=item.citation_id,
                source=self.source,
                query=self.query,
                summary=item.summary,
                observed_at=item.observed_at,
            )
            for item in self.items
        )


class ToolCallError(Exception):
    """A tool call failed: unknown tool, bad arguments, or the system behind it failed."""

    def __init__(self, tool: str, message: str) -> None:
        super().__init__(f"{tool}: {message}")
        self.tool = tool


class UnknownToolError(ToolCallError):
    """No connected server offers a tool by this name."""

    def __init__(self, tool: str) -> None:
        super().__init__(tool, "no connected tool server offers this tool")
