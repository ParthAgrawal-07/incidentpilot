"""PgVectorIndex and indexing on real Postgres with pgvector (IP-18)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from benchmark.retrieval_eval import corpus, evaluate, load_queries
from incidentpilot.adapters.incident_memory import RetrievalIncidentMemory
from incidentpilot.adapters.postgres import PgVectorIndex, PostgresStateStore
from incidentpilot.bootstrap import index_documents, retriever
from incidentpilot.config import Settings
from incidentpilot.domain.memory import past_incident
from incidentpilot.domain.run import RunStatus
from incidentpilot.retrieval import Document, HashingEmbedder
from tests.integration.conftest import Services
from tests.unit.test_incident_memory import ALERT, resolved

RUNBOOKS = Path(__file__).parents[2] / "runbooks"


def doc(doc_id: str, title: str, text: str, kind: str = "runbook") -> Document:
    return Document(doc_id, kind, title, text, {"source": doc_id})


async def add(index: PgVectorIndex, documents: list[Document]) -> None:
    embedder = HashingEmbedder()
    await index.upsert(documents, await embedder.embed([d.content for d in documents]))


async def test_upsert_replaces_by_id_and_fetch_returns_documents(engine: AsyncEngine) -> None:
    index = PgVectorIndex(engine)
    await add(index, [doc("a", "Disk full", "the volume is at 99%"), doc("b", "Slow", "latency")])
    await add(index, [doc("a", "Disk nearly full", "the volume is at 95%")])
    await index.upsert([], [])
    assert await index.count() == 2
    fetched = await index.fetch(["a", "missing"])
    assert list(fetched) == ["a"]
    assert fetched["a"] == doc("a", "Disk nearly full", "the volume is at 95%")
    assert await index.fetch([]) == {}


async def test_vector_and_keyword_search_rank_and_filter_by_kind(engine: AsyncEngine) -> None:
    index = PgVectorIndex(engine)
    await add(
        index,
        [
            doc("rb-memory", "Memory keeps growing", "resident memory grows until killed"),
            doc("rb-latency", "A service is slow", "p95 latency above 500 ms"),
            doc("inc-1", "Memory growth on orders", "the cache was never evicted", "incident"),
        ],
    )
    [query] = await HashingEmbedder().embed(["memory keeps growing"])
    by_vector = await index.vector_search(query, 3)
    assert by_vector[0].id == "rb-memory"
    assert by_vector[0].score > by_vector[-1].score
    assert [s.id for s in await index.vector_search(query, 3, kind="incident")] == ["inc-1"]
    by_words = await index.keyword_search("memory growing", 3)
    assert by_words[0].id == "rb-memory"
    assert {s.id for s in by_words} == {"rb-memory", "inc-1"}
    assert [s.id for s in await index.keyword_search("memory", 3, kind="incident")] == ["inc-1"]
    assert await index.keyword_search("the and of", 3) == []
    assert await index.keyword_search("zebra", 3) == []
    assert await index.count("incident") == 1


async def test_vectors_must_have_the_column_dimension(engine: AsyncEngine) -> None:
    index = PgVectorIndex(engine)
    with pytest.raises(ValueError, match="embeddings must have 256 values, got 3"):
        await index.upsert([doc("a", "t", "x")], [[0.1, 0.2, 0.3]])
    with pytest.raises(ValueError, match="exactly one vector"):
        await index.upsert([doc("a", "t", "x")], [])


async def test_incident_memory_on_postgres_finds_a_remembered_incident(
    engine: AsyncEngine,
) -> None:
    memory = RetrievalIncidentMemory(retriever(PgVectorIndex(engine)))
    incident = resolved()
    remembered = past_incident(incident)
    assert remembered is not None
    await memory.remember(remembered)
    found = await memory.similar(ALERT, 3)
    assert [p.id for p in found] == [remembered.id]
    assert found[0].root_cause == "the order cache is never evicted"


async def test_index_command_indexes_runbooks_and_resolved_runs(
    engine: AsyncEngine, services: Services
) -> None:
    store = PostgresStateStore(engine)
    await store.save_run(resolved())
    await store.save_run(resolved(status=RunStatus.FAILED))
    settings = Settings(
        _env_file=None, database_url=SecretStr(services.database_url), runbooks_dir=RUNBOOKS
    )
    sections, incidents = await index_documents(settings)
    assert sections >= 40
    assert incidents == 1
    index = PgVectorIndex(engine)
    assert await index.count("runbook") == sections
    assert await index.count("incident") == 1
    assert await index_documents(settings) == (sections, incidents)  # safe to run again
    assert await index.count() == sections + 1


async def test_the_evaluation_runs_on_postgres(engine: AsyncEngine) -> None:
    search = retriever(PgVectorIndex(engine))
    await search.add(corpus())
    scores = {s.variant: s for s in await evaluate(search, load_queries())}
    assert all(0.0 <= s.recall <= 1.0 and 0.0 <= s.ndcg <= 1.0 for s in scores.values())
    assert scores["hybrid (RRF)"].recall >= 0.5
