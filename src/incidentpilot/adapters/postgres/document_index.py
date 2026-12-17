"""PgVectorIndex: the retrieval ``DocumentIndex`` on Postgres (IP-18, ADR-0019).

Vector search orders by pgvector's cosine distance (``<=>``, served by an HNSW index).
Keyword search uses Postgres full-text search: the query's words (``plainto_tsquery``, then
ORed) matched against a generated, weighted ``tsvector`` (title A, body B; GIN index) and
ranked with ``ts_rank_cd`` normalised by document length. That is BM25-like (term frequency,
field weights, length normalisation) but not BM25: it has no inverse document frequency, and
Postgres does not split CamelCase words the way ``incidentpilot.retrieval.terms`` does.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from incidentpilot.adapters.postgres.tables import EMBEDDING_DIMENSION
from incidentpilot.retrieval import Document, Scored

_UPSERT = text(
    """
    INSERT INTO documents (id, kind, title, body, metadata, embedding, updated_at)
    VALUES (:id, :kind, :title, :body, CAST(:metadata AS jsonb), CAST(:embedding AS vector), now())
    ON CONFLICT (id) DO UPDATE SET
        kind = EXCLUDED.kind, title = EXCLUDED.title, body = EXCLUDED.body,
        metadata = EXCLUDED.metadata, embedding = EXCLUDED.embedding, updated_at = now()
    """
)
_VECTOR = text(
    """
    SELECT id, 1 - (embedding <=> CAST(:embedding AS vector)) AS score FROM documents
    WHERE CAST(:kind AS text) IS NULL OR kind = :kind
    ORDER BY embedding <=> CAST(:embedding AS vector), id LIMIT :limit
    """
)
# OR the query's words (websearch_to_tsquery would AND them, which finds nothing for most
# questions); normalisation 1 divides the rank by 1 + log(document length).
_KEYWORD = text(
    """
    WITH q AS (
        SELECT NULLIF(replace(plainto_tsquery('english', :query)::text, '&', '|'), '')
            AS words
    )
    SELECT id, ts_rank_cd(search, to_tsquery('english', q.words), 1) AS score
    FROM documents, q
    WHERE q.words IS NOT NULL AND search @@ to_tsquery('english', q.words)
      AND (CAST(:kind AS text) IS NULL OR kind = :kind)
    ORDER BY score DESC, id LIMIT :limit
    """
)
_FETCH = text("SELECT id, kind, title, body, metadata FROM documents WHERE id = ANY(:ids)")


def _vector_literal(vector: Sequence[float]) -> str:
    if len(vector) != EMBEDDING_DIMENSION:
        msg = f"embeddings must have {EMBEDDING_DIMENSION} values, got {len(vector)}"
        raise ValueError(msg)
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


class PgVectorIndex:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def upsert(self, documents: Sequence[Document], vectors: Sequence[list[float]]) -> None:
        if len(documents) != len(vectors):
            msg = "every document needs exactly one vector"
            raise ValueError(msg)
        if not documents:
            return
        rows = [
            {
                "id": d.id,
                "kind": d.kind,
                "title": d.title,
                "body": d.text,
                "metadata": json.dumps(dict(d.metadata)),
                "embedding": _vector_literal(v),
            }
            for d, v in zip(documents, vectors, strict=True)
        ]
        async with self._engine.begin() as connection:
            await connection.execute(_UPSERT, rows)

    async def vector_search(
        self, vector: list[float], limit: int, kind: str | None = None
    ) -> list[Scored]:
        params = {"embedding": _vector_literal(vector), "kind": kind, "limit": limit}
        async with self._engine.connect() as connection:
            rows = (await connection.execute(_VECTOR, params)).all()
        return [Scored(row.id, float(row.score)) for row in rows]

    async def keyword_search(self, query: str, limit: int, kind: str | None = None) -> list[Scored]:
        async with self._engine.connect() as connection:
            rows = (
                await connection.execute(_KEYWORD, {"query": query, "kind": kind, "limit": limit})
            ).all()
        return [Scored(row.id, float(row.score)) for row in rows]

    async def fetch(self, ids: Sequence[str]) -> dict[str, Document]:
        if not ids:
            return {}
        async with self._engine.connect() as connection:
            rows = (await connection.execute(_FETCH, {"ids": list(ids)})).all()
        return {
            row.id: Document(row.id, row.kind, row.title, row.body, dict(row.metadata))
            for row in rows
        }

    async def count(self, kind: str | None = None) -> int:
        """How many documents are indexed (of one kind)."""
        query = text(
            "SELECT count(*) FROM documents WHERE CAST(:kind AS text) IS NULL OR kind = :kind"
        )
        async with self._engine.connect() as connection:
            return int((await connection.execute(query, {"kind": kind})).scalar_one())
