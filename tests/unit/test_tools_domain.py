"""Domain tool results and the evidence they turn into."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from incidentpilot.domain.findings import Evidence
from incidentpilot.domain.tools import (
    ToolCallError,
    ToolItem,
    ToolResult,
    UnknownToolError,
)

AT = datetime(2026, 12, 15, 20, tzinfo=UTC)


def result(*ids: str) -> ToolResult:
    return ToolResult(
        tool="search_logs",
        source="loki",
        query='{service="payments"}',
        items=tuple(
            ToolItem(citation_id=i, observed_at=AT, summary=f"line {i}", data={"n": n})
            for n, i in enumerate(ids)
        ),
    )


def test_evidence_carries_citation_ids() -> None:
    evidence = result("log:a", "log:b").evidence()
    assert evidence == (
        Evidence(
            id="log:a",
            source="loki",
            query='{service="payments"}',
            summary="line log:a",
            observed_at=AT,
        ),
        Evidence(
            id="log:b",
            source="loki",
            query='{service="payments"}',
            summary="line log:b",
            observed_at=AT,
        ),
    )


def test_citation_ids() -> None:
    assert result("log:a", "log:b", "log:a").citation_ids() == {"log:a", "log:b"}
    assert result().citation_ids() == frozenset()
    assert result().evidence() == ()


def test_results_are_frozen_and_strict() -> None:
    res = result("log:a")
    with pytest.raises(ValidationError):
        res.tool = "x"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        ToolItem(citation_id="", observed_at=AT, summary="s")
    with pytest.raises(ValidationError):
        ToolResult(tool="t", source="s", query="q", unexpected=1)  # type: ignore[call-arg]


def test_evidence_id_is_optional_but_never_empty() -> None:
    assert Evidence(source="s", query="q", summary="x", observed_at=AT).id is None
    with pytest.raises(ValidationError):
        Evidence(id="", source="s", query="q", summary="x", observed_at=AT)


def test_errors_name_the_tool() -> None:
    error = ToolCallError("query_metrics", "boom")
    assert error.tool == "query_metrics"
    assert str(error) == "query_metrics: boom"
    unknown = UnknownToolError("nope")
    assert isinstance(unknown, ToolCallError)
    assert "no connected tool server" in str(unknown)
