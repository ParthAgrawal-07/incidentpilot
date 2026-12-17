"""What is indexed and what a search returns."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

Mode = Literal["vector", "keyword", "hybrid"]
"""Which searches answer a query: one of the two alone, or both fused (and reranked)."""


@dataclass(frozen=True)
class Document:
    """One indexed piece of text: a runbook section or a resolved incident.

    ``id`` is what an agent cites (``runbook:<id>#<anchor>``, ``incident:<run id>``). ``kind``
    lets one index hold both and a search ask for one.
    """

    id: str
    kind: str
    title: str
    text: str
    metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id or not self.kind:
            msg = "a document needs an id and a kind"
            raise ValueError(msg)

    @property
    def content(self) -> str:
        """What is embedded and searched: the title, then the text."""
        return f"{self.title}\n{self.text}"


@dataclass(frozen=True)
class Scored:
    """A document id with the score one search gave it (higher is better)."""

    id: str
    score: float


@dataclass(frozen=True)
class Retrieved:
    """A search result: the document, its final score and where each search ranked it."""

    document: Document
    score: float
    vector_rank: int | None = None
    keyword_rank: int | None = None
