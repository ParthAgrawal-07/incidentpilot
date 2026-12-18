"""What a step found, and the evidence behind it.

FR-3 and FR-4: every piece of evidence keeps its source and when it was observed, and a
finding with no evidence cannot be built, so an uncited claim never reaches the report.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class RootCauseCategory(StrEnum):
    """Kinds of root cause, the same seven the benchmark's ground truth uses."""

    CODE_CHANGE = "code_change"
    CONFIG = "config"
    APPLICATION = "application"
    RESOURCE = "resource"
    DATABASE = "database"
    NETWORK = "network"
    AVAILABILITY = "availability"


class Evidence(BaseModel):
    """One observation from a tool, e.g. a PromQL result or a log line.

    ``id`` is the citation id the tool returned with the observation (for example
    ``log:3f9c...`` or ``commit:1a2b...``). Agents only cite ids a tool actually gave them, so a
    reader can look every claim up again.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str | None = Field(
        default=None, min_length=1, description="Citation id the tool returned, if any."
    )
    source: str = Field(min_length=1, description="Tool it came from, e.g. prometheus.")
    query: str = Field(min_length=1, description="What was asked, so it can be replayed.")
    summary: str = Field(min_length=1, description="What the result showed.")
    observed_at: datetime


class CausalRole(StrEnum):
    CAUSE = "cause"
    CONTRIBUTOR = "contributor"
    SYMPTOM = "symptom"
    UNCERTAIN = "uncertain"


class Finding(BaseModel):
    """A claim a step makes about the incident, with the evidence that supports it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: CausalRole | None = None
    step_id: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    service: str | None = Field(default=None, description="Service the claim points at.")
    category: RootCauseCategory | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: tuple[Evidence, ...] = Field(min_length=1)
    contradicted_by: tuple[str, ...] = Field(
        default=(), description="Evidence ids the critic said contradict the claim (IP-32)."
    )
