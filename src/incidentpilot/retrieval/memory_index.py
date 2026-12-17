"""An in-memory ``DocumentIndex``: cosine similarity and BM25. Used by the Repo/Runbook MCP
server (a few dozen runbook sections) and by tests; Postgres serves the shared index."""

from __future__ import annotations

from collections.abc import Sequence

from incidentpilot.retrieval.bm25 import BM25
from incidentpilot.retrieval.model import Document, Scored


class InMemoryIndex:
    def __init__(self) -> None:
        self._docs: dict[str, Document] = {}
        self._vectors: dict[str, list[float]] = {}
        self._bm25: BM25 | None = None

    def __len__(self) -> int:
        return len(self._docs)

    async def upsert(self, documents: Sequence[Document], vectors: Sequence[list[float]]) -> None:
        if len(documents) != len(vectors):
            msg = "every document needs exactly one vector"
            raise ValueError(msg)
        for document, vector in zip(documents, vectors, strict=True):
            self._docs[document.id] = document
            self._vectors[document.id] = list(vector)
        self._bm25 = None

    def _ids(self, kind: str | None) -> list[str]:
        return [i for i, d in self._docs.items() if kind is None or d.kind == kind]

    async def vector_search(
        self, vector: list[float], limit: int, kind: str | None = None
    ) -> list[Scored]:
        scored = [
            Scored(i, sum(a * b for a, b in zip(vector, self._vectors[i], strict=True)))
            for i in self._ids(kind)
        ]
        scored.sort(key=lambda s: -s.score)
        return scored[:limit]

    async def keyword_search(self, query: str, limit: int, kind: str | None = None) -> list[Scored]:
        ids = list(self._docs)
        if self._bm25 is None:
            self._bm25 = BM25([(self._docs[i].title, self._docs[i].text) for i in ids])
        wanted = set(self._ids(kind))
        scored = [
            Scored(i, s)
            for i, s in zip(ids, self._bm25.scores(query), strict=True)
            if s > 0 and i in wanted
        ]
        scored.sort(key=lambda s: -s.score)
        return scored[:limit]

    async def fetch(self, ids: Sequence[str]) -> dict[str, Document]:
        return {i: self._docs[i] for i in ids if i in self._docs}
