"""HybridRetriever: vector and keyword search, fused with RRF, the top candidates reranked."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from incidentpilot.retrieval.fusion import DEFAULT_K, reciprocal_rank_fusion
from incidentpilot.retrieval.model import Document, Mode, Retrieved, Scored
from incidentpilot.retrieval.ports import DocumentIndex, Embedder, Reranker
from incidentpilot.retrieval.text import terms


class HybridRetriever:
    """Finds documents for a query.

    ``hybrid`` (the default) runs both searches for ``candidates`` documents each, fuses the
    two rankings with reciprocal rank fusion, reranks the fused top ``candidates`` and returns
    the best ``limit``. ``vector`` and ``keyword`` run one search alone, for comparison.
    """

    def __init__(
        self,
        index: DocumentIndex,
        embedder: Embedder,
        reranker: Reranker | None = None,
        *,
        candidates: int = 20,
        rrf_k: int = DEFAULT_K,
    ) -> None:
        if candidates < 1:
            msg = f"candidates must be at least 1, got {candidates}"
            raise ValueError(msg)
        self.index = index
        self.embedder = embedder
        self.reranker = reranker
        self.candidates = candidates
        self.rrf_k = rrf_k

    async def add(self, documents: Sequence[Document]) -> None:
        """Embed and index documents (same id replaces)."""
        if documents:
            vectors = await self.embedder.embed([d.content for d in documents])
            await self.index.upsert(documents, vectors)

    async def search(
        self,
        query: str,
        limit: int = 5,
        *,
        kind: str | None = None,
        mode: Mode = "hybrid",
        rerank: bool = True,
    ) -> list[Retrieved]:
        if limit < 1:
            msg = f"limit must be at least 1, got {limit}"
            raise ValueError(msg)
        if not terms(query):  # blank or only common words: nothing to match (and a zero vector)
            return []
        by_vector, by_keyword = await asyncio.gather(
            self._vector(query, kind) if mode != "keyword" else _nothing(),
            self.index.keyword_search(query, self.candidates, kind)
            if mode != "vector"
            else _nothing(),
        )
        vector_rank = {s.id: r for r, s in enumerate(by_vector, start=1)}
        keyword_rank = {s.id: r for r, s in enumerate(by_keyword, start=1)}
        if mode == "vector":
            ranked = by_vector
        elif mode == "keyword":
            ranked = by_keyword
        else:
            ranked = reciprocal_rank_fusion(
                [[s.id for s in by_vector], [s.id for s in by_keyword]], self.rrf_k
            )[: self.candidates]
        documents = await self.index.fetch([s.id for s in ranked])
        ranked = [s for s in ranked if s.id in documents]
        if mode == "hybrid" and rerank and self.reranker is not None and ranked:
            scores = await self.reranker.score(query, [documents[s.id] for s in ranked])
            order = {s.id: i for i, s in enumerate(ranked)}
            ranked = sorted(
                (Scored(s.id, score) for s, score in zip(ranked, scores, strict=True)),
                key=lambda s: (-s.score, order[s.id]),
            )
        return [
            Retrieved(documents[s.id], s.score, vector_rank.get(s.id), keyword_rank.get(s.id))
            for s in ranked[:limit]
        ]

    async def _vector(self, query: str, kind: str | None) -> list[Scored]:
        [vector] = await self.embedder.embed([query])
        return await self.index.vector_search(vector, self.candidates, kind)


async def _nothing() -> list[Scored]:
    return []
