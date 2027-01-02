"""MaterialTools: answers the investigators from what a person gave us (ADR-0072).

The logs, metrics and code agents ask the same questions as for any other run. This ToolPort knows
only one incident's material, so nothing it says can come from our own systems or from anyone else's
run, and there is no address in it that a person could make the server call.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from functools import cached_property

from pydantic import JsonValue

from incidentpilot.domain.material import (
    CHANGES_SOURCE,
    LOGS_SOURCE,
    METRICS_SOURCE,
    Change,
    Entry,
    Material,
    Series,
    read_changes,
    read_logs,
    read_metrics,
)
from incidentpilot.domain.telemetry import family
from incidentpilot.domain.tools import (
    ToolCallError,
    ToolItem,
    ToolResult,
    ToolSpec,
    UnknownToolError,
)

MOST_LINES = 50
MOST_CHANGES = 20
LINE_CHARS = 1_200
_ASKED_SERVICE = re.compile(r'service="((?:[^"\\]|\\.)*)"')
_LEVELS_ASKED = "level=~"

_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dependency", re.compile(r"(?i)upstream|dependenc|downstream")),
    ("db_latency", re.compile(r"(?i)\b(db|sql|query|queries|postgres\w*|mysql|database)\b")),
    ("errors", re.compile(r"(?i)error|5xx|\b5\d\d\b|fail|exception")),
    ("latency", re.compile(r"(?i)latency|duration|response time|\bp\d\d|percentile")),
    ("memory", re.compile(r"(?i)memory|\bmem\b|\brss\b|heap")),
)
"""Which of the metrics agent's questions a column answers, by its name. Every other column answers
the one about the service as a whole, so each is shown once and none is lost."""


def _kind(name: str) -> str:
    spaced = re.sub(r"[_./]", " ", name)
    return next((kind for kind, pattern in _KINDS if pattern.search(spaced)), "other")


def _id(kind: str, *parts: object) -> str:
    digest = hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()
    return f"{kind}:{digest[:16]}"


def _clip(text: str) -> str:
    """Both ends of a long entry: a stack trace names the error on its last line."""
    if len(text) <= LINE_CHARS:
        return text
    return f"{text[: LINE_CHARS // 2]}…{text[-LINE_CHARS // 2 :]}"


class MaterialTools:
    """A ToolPort over one Material."""

    def __init__(self, material: Material) -> None:
        self._material = material

    @cached_property
    def _logs(self) -> tuple[Entry, ...]:
        return read_logs(self._material)

    @cached_property
    def _series(self) -> tuple[Series, ...]:
        return read_metrics(self._material)

    @cached_property
    def _changes(self) -> tuple[Change, ...]:
        return read_changes(self._material)

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        names = ("query_metrics", "search_logs", "recent_commits", "search_runbooks")
        return tuple(ToolSpec(name=name) for name in names)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        if tool == "search_logs":
            return self._search_logs(tool, str(arguments.get("logql", "")), arguments.get("limit"))
        if tool == "query_metrics":
            return self._query_metrics(tool, str(arguments.get("promql", "")))
        if tool == "recent_commits":
            return self._recent_changes(tool, str(arguments.get("service", "")))
        if tool == "search_runbooks":  # ours are about our demo shop
            return ToolResult(tool=tool, source="runbooks", query="no runbooks were given")
        raise UnknownToolError(tool)

    def _service(self, tool: str, query: str) -> str:
        asked = _ASKED_SERVICE.search(query)
        if asked is None:
            raise ToolCallError(tool, "the query names no service")
        return asked.group(1)

    def _search_logs(self, tool: str, logql: str, limit: JsonValue) -> ToolResult:
        service = self._service(tool, logql)
        mine = [entry for entry in self._logs if entry.service == service]
        trouble = [entry for entry in mine if entry.trouble]
        if _LEVELS_ASKED in logql:
            found, said = trouble, f"errors and warnings of {service} in the logs you gave"
        elif not trouble:
            found, said = mine, f"the logs of {service} you gave, which show no errors"
        else:  # the first question has shown them
            found, said = [], f"other errors of {service} in the logs you gave"
        most = min(limit, MOST_LINES) if isinstance(limit, int) else MOST_LINES
        start = self._material.started_at
        nearest = sorted(found, key=lambda entry: abs(entry.at - start))[:most]
        items = tuple(
            ToolItem(
                citation_id=_id("log", entry.at, entry.service, entry.text),
                observed_at=entry.at,
                summary=f"{entry.service}: {_clip(entry.text)}"
                # A JSON line stays as it is, so that its fields can still be read.
                + ("" if entry.timed or entry.text[:1] == "{" else " (no time given)"),
            )
            for entry in sorted(nearest, key=lambda entry: entry.at, reverse=True)
        )
        return ToolResult(
            tool=tool,
            source=LOGS_SOURCE,
            query=said,
            items=_unique(items),
            truncated=len(found) > most,
        )

    def _query_metrics(self, tool: str, promql: str) -> ToolResult:
        service = self._service(tool, promql)
        asked = family(promql) or "other"
        items = tuple(
            self._series_item(series)
            for series in self._series
            if series.service == service and _kind(series.name) == asked
        )
        said = f"{asked.replace('_', ' ')} metrics of {service} in the table you gave"
        return ToolResult(tool=tool, source=METRICS_SOURCE, query=said, items=_unique(items))

    def _series_item(self, series: Series) -> ToolItem:
        values = [value for _, value in series.points]
        stats = {
            "last": values[-1],
            "min": min(values),
            "max": max(values),
            "mean": sum(values) / len(values),
        }
        shown = ", ".join(f"{name} {value:.4g}" for name, value in stats.items())
        name = series.name.replace('"', "'")
        head = f'{{series="{name}",service="{series.service}"}}'
        return ToolItem(
            citation_id=_id("metric", series.name, series.points),
            observed_at=series.points[-1][0],
            summary=f"{head}: {shown} over {len(values)} points. {self._trend(series.points)}",
        )

    def _trend(self, points: Sequence[tuple[datetime, float]]) -> str:
        """What it was before the incident, at its start, and at its peak and low after that."""
        start = self._material.started_at
        before = [point for point in points if point[0] < start]
        after = [point for point in points if point[0] >= start]

        def told(name: str, point: tuple[datetime, float]) -> str:
            return f"{name} {point[1]:.4g} at {point[0]:%H:%M:%S}Z"

        parts = [told("before", before[-1])] if before else []
        if after:
            parts += [
                told("at start", after[0]),
                told("peak", max(after, key=lambda point: point[1])),
                told("low", min(after, key=lambda point: point[1])),
            ]
        return f"Around {start:%H:%M:%S}Z: " + "; ".join(parts)

    def _recent_changes(self, tool: str, service: str) -> ToolResult:
        mine = [change for change in self._changes if change.service == service]
        dated = [change for change in mine if change.at is not None]
        items = tuple(
            ToolItem(
                # Only a change with a time can be told to have come just before the incident.
                citation_id=_id("commit" if change.at else "change", change.at, change.text),
                observed_at=change.at or self._material.started_at,
                summary=_clip(change.text) + ("" if change.at else " (no time given)"),
            )
            for change in (*dated, *(change for change in mine if change.at is None))[:MOST_CHANGES]
        )
        since = min((change.at for change in dated if change.at), default=self._material.started_at)
        return ToolResult(
            tool=tool,
            source=CHANGES_SOURCE,
            query=f"commits to {service} since {since.isoformat()}",
            items=_unique(items),
            truncated=len(mine) > MOST_CHANGES,
        )


def _unique(items: tuple[ToolItem, ...]) -> tuple[ToolItem, ...]:
    return tuple({item.citation_id: item for item in items}.values())
