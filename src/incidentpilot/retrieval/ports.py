"""What hybrid retrieval needs from the outside: embeddings, an index and a reranker."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from incidentpilot.retrieval.model import Document, Scored


class Embedder(Protocol):
    """Turns texts into vectors of a fixed length. Similar texts get nearby vectors."""

    @property
    def dimension(self) -> int: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class DocumentIndex(Protocol):
    """Stores documents with their vectors and searches them both ways."""

    async def upsert(self, documents: Sequence[Document], vectors: Sequence[list[float]]) -> None:
        """Add documents, replacing any with the same id."""
        ...

    async def vector_search(
        self, vector: list[float], limit: int, kind: str | None = None
    ) -> list[Scored]:
        """Nearest documents by cosine similarity, best first."""
        ...

    async def keyword_search(self, query: str, limit: int, kind: str | None = None) -> list[Scored]:
        """Documents ranked by full-text relevance, best first; none that share no term."""
        ...

    async def fetch(self, ids: Sequence[str]) -> dict[str, Document]:
        """The documents with these ids (ids not found are left out)."""
        ...


class Reranker(Protocol):
    """Scores each (query, document) pair together. Slower than either search, so it only
    sees the fused top candidates."""

    async def score(self, query: str, documents: Sequence[Document]) -> list[float]: ...
