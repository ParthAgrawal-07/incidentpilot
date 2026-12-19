"""Pieces shared by every tool server: the cited-result envelope, citation ids and caps."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field

CITATION_HASH_CHARS = 16
"""Hex characters of SHA-256 kept in a citation id: 64 bits, collision-free at our scale."""


def citation_id(kind: str, *parts: object) -> str:
    """A stable id ``<kind>:<hash>`` for an observation; the same parts give the same id.

    The parts are serialised as canonical JSON (sorted keys, no spaces), so dict order and
    whitespace never change an id.
    """
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:CITATION_HASH_CHARS]
    return f"{kind}:{digest}"


def clip(text: str, max_chars: int) -> tuple[str, bool]:
    """Cut the middle out of text to fit max_chars (an ellipsis marks it); say whether it was
    cut. Both ends stay: a traceback names the error on its last line."""
    if len(text) <= max_chars:
        return text, False
    kept = max(max_chars - 1, 0)
    tail = kept // 2
    return text[: kept - tail] + "…" + text[len(text) - tail :], True


class CitedItem(BaseModel):
    """Fields every returned item has. Tool-specific items add their own fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    citation_id: str = Field(description="Stable id to cite this item in a finding.")
    observed_at: datetime = Field(description="When the observation was made (UTC).")
    summary: str = Field(description="Short readable text for an agent or a person.")


class CitedResult(BaseModel):
    """Envelope of every tool result: what was asked, the items, and whether it was capped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str = Field(description="System that answered, e.g. prometheus.")
    query: str = Field(description="The query as run, so it can be replayed.")
    truncated: bool = Field(default=False, description="True when items or text were capped.")
    total: int = Field(ge=0, description="Items available before capping.")


class TimeRangeError(ValueError):
    """A start/end pair is unusable (end before start, or too long)."""


def check_range(start: datetime, end: datetime, max_span: timedelta) -> None:
    """Raise TimeRangeError unless start < end, both are timezone-aware, and the span fits."""
    if start.tzinfo is None or end.tzinfo is None:
        msg = "start and end must include a timezone, e.g. 2026-12-21T09:00:00Z"
        raise TimeRangeError(msg)
    if end <= start:
        msg = "end must be after start"
        raise TimeRangeError(msg)
    if end - start > max_span:
        msg = f"time range is longer than the {max_span} limit"
        raise TimeRangeError(msg)
