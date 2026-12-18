"""ToolResultGuard: every tool result goes through the guardrail chain before an agent keeps it.

``ToolCalls`` (the only way an agent reaches a tool) passes each result here. Each item's
summary, the only tool text a model ever reads, goes through the full chain: invisible
characters stripped, secrets and personal data redacted, size limited, and screened for
instructions. String values in ``data`` and the query are redacted too, because evidence is
stored and shown to people. Citation ids are never changed, so a withheld item can still be
cited and a person can look at the original in the source system (ADR-0018).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from pydantic import JsonValue

from incidentpilot.domain.guardrails import (
    Guardrail,
    Screened,
    default_chain,
    redaction_chain,
    screen,
)
from incidentpilot.domain.ports.injection_classifier import InjectionClassifier
from incidentpilot.domain.tools import ToolItem, ToolResult

EXCERPT_TOOLS = frozenset({"show_diff", "search_runbooks", "search_logs", "query_metrics"})
"""Tools whose items carry an excerpt in ``data["text"]``: diff hunks, runbook sections, log
context and metric trends. The excerpt joins the summary, so the full chain screens it."""


@dataclass(frozen=True)
class GuardReport:
    """What the guardrails did to one tool result."""

    redactions: int = 0
    withheld: int = 0
    cut: int = 0
    flags: tuple[str, ...] = ()


@dataclass
class _Tally:
    redactions: int = 0
    withheld: int = 0
    cut: int = 0
    flags: list[str] = field(default_factory=list)

    def add(self, screened: Screened) -> str:
        self.redactions += len(screened.redactions)
        self.withheld += int(screened.withheld)
        self.cut += screened.cut
        self.flags.extend(f for f in screened.flags if f not in self.flags)
        return screened.text

    def report(self) -> GuardReport:
        return GuardReport(self.redactions, self.withheld, self.cut, tuple(self.flags))


class ToolResultGuard:
    """Run tool results through the guardrails. Items are screened concurrently."""

    def __init__(self, model_chain: Guardrail, stored_chain: Guardrail | None = None) -> None:
        self._model = model_chain
        self._stored = stored_chain or redaction_chain()

    async def screen(self, result: ToolResult) -> tuple[ToolResult, GuardReport]:
        tally = _Tally()
        query = tally.add(await screen(self._stored, result.query))
        items = await asyncio.gather(
            *(self._item(item, tally, result.tool) for item in result.items)
        )
        guarded = result.model_copy(update={"query": query, "items": tuple(items)})
        return guarded, tally.report()

    async def _item(self, item: ToolItem, tally: _Tally, tool: str) -> ToolItem:
        # Screen the combined excerpt as model input, never expose raw data fields.
        text = item.summary
        excerpt = item.data.get("text")
        if tool in EXCERPT_TOOLS and isinstance(excerpt, str) and excerpt:
            text += "\n" + excerpt
        summary = tally.add(await screen(self._model, text))
        data = {key: await self._value(value, tally) for key, value in item.data.items()}
        return item.model_copy(update={"summary": summary, "data": data})

    async def _value(self, value: JsonValue, tally: _Tally) -> JsonValue:
        if isinstance(value, str):
            return tally.add(await screen(self._stored, value))
        if isinstance(value, list):
            return [await self._value(v, tally) for v in value]
        if isinstance(value, dict):
            return {k: await self._value(v, tally) for k, v in value.items()}
        return value


def default_guard(
    classifier: InjectionClassifier | None = None,
    *,
    max_chars: int = 1500,
    threshold: float = 0.5,
    fail_closed: bool = False,
) -> ToolResultGuard:
    """The guard bootstrap wires in: the full chain, with the classifier when one is set."""
    return ToolResultGuard(
        default_chain(classifier, max_chars=max_chars, threshold=threshold, fail_closed=fail_closed)
    )
