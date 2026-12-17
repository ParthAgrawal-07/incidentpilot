"""Hybrid retrieval (IP-18): text, fusion, metrics, embedder, BM25, index, reranker, retriever."""

from __future__ import annotations

import math
from collections.abc import Sequence

import pytest

from incidentpilot.retrieval import (
    BM25,
    Document,
    HashingEmbedder,
    HybridRetriever,
    InMemoryIndex,
    LexicalReranker,
    Reranker,
    Scored,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank_fusion,
    terms,
)
from incidentpilot.retrieval.rerank import _window
from incidentpilot.retrieval.text import stem


def doc(doc_id: str, title: str, text: str = "", kind: str = "runbook") -> Document:
    return Document(doc_id, kind, title, text)


# ---------- text ----------


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("errors", "error"),
        ("timeouts", "timeout"),
        ("restarting", "restart"),
        ("rolled", "roll"),
        ("queries", "query"),
        ("caches", "cach"),
        ("is", "is"),
        ("bus", "bus"),
        ("uses", "uses"),
    ],
)
def test_stem_drops_one_suffix_when_four_letters_stay(word: str, expected: str) -> None:
    assert stem(word) == expected


def test_terms_lowercase_split_and_drop_common_words() -> None:
    assert terms("The HTTP_request timed out, and Errors were 5xx!") == [
        "http",
        "request",
        "timed",
        "out",
        "error",
        "5xx",
    ]
    assert terms("a an the") == []
    assert terms("MemoryGrowth on HTTPServer") == ["memory", "growth", "httpserver"]


# ---------- fusion ----------


def test_rrf_rewards_documents_both_rankings_agree_on() -> None:
    fused = reciprocal_rank_fusion([["a", "b"], ["b", "c"]], k=60)
    assert [s.id for s in fused] == ["b", "a", "c"]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)


def test_rrf_ties_keep_first_appearance_and_repeats_count_once() -> None:
    fused = reciprocal_rank_fusion([["x", "x", "y"], ["y", "x"]], k=1)
    assert [s.id for s in fused] == ["x", "y"]
    assert fused[0].score == pytest.approx(1 / 2 + 1 / 3)
    assert reciprocal_rank_fusion([]) == []


def test_rrf_needs_a_positive_k() -> None:
    with pytest.raises(ValueError, match="k must be at least 1"):
        reciprocal_rank_fusion([["a"]], k=0)


# ---------- metrics ----------


def test_recall_counts_relevant_documents_in_the_top_k() -> None:
    relevant = {"a": 2, "b": 1, "z": 0}
    assert recall_at_k(["a", "x", "b"], relevant, 3) == 1.0
    assert recall_at_k(["a", "x", "b"], relevant, 2) == 0.5
    assert recall_at_k(["x"], relevant, 5) == 0.0


def test_ndcg_is_one_for_the_ideal_order_and_lower_otherwise() -> None:
    relevant = {"a": 2, "b": 1}
    assert ndcg_at_k(["a", "b", "x"], relevant, 5) == pytest.approx(1.0)
    swapped = ndcg_at_k(["b", "a"], relevant, 5)
    ideal = 3 + 1 / math.log2(3)
    assert swapped == pytest.approx((1 + 3 / math.log2(3)) / ideal)
    assert ndcg_at_k(["x", "y"], relevant, 2) == 0.0


@pytest.mark.parametrize("metric", [recall_at_k, ndcg_at_k])
def test_metrics_need_k_and_a_relevant_document(metric: object) -> None:
    assert callable(metric)
    with pytest.raises(ValueError, match="k must be at least 1"):
        metric(["a"], {"a": 1}, 0)
    with pytest.raises(ValueError, match="needs at least one relevant document"):
        metric(["a"], {"a": 0}, 5)


# ---------- hashing embedder ----------


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_embeddings_are_deterministic_unit_vectors_of_the_set_length() -> None:
    embedder = HashingEmbedder(64)
    [one, two] = await embedder.embed(["memory keeps growing", "memory keeps growing"])
    assert embedder.dimension == 64
    assert len(one) == 64
    assert one == two
    assert math.isclose(math.sqrt(sum(x * x for x in one)), 1.0)


async def test_similar_texts_are_closer_than_unrelated_ones() -> None:
    embedder = HashingEmbedder()
    query, near, far = await embedder.embed(
        ["memory growth in orders", "orders memory keeps growing", "payments fee config value"]
    )
    assert cosine(query, near) > cosine(query, far)


async def test_text_without_terms_embeds_to_zeros_and_dimension_is_checked() -> None:
    assert await HashingEmbedder(8).embed(["the and of"]) == [[0.0] * 8]
    with pytest.raises(ValueError, match="dimension must be at least 8"):
        HashingEmbedder(4)


# ---------- BM25 ----------


def test_bm25_prefers_rare_words_short_documents_and_titles() -> None:
    bm25 = BM25(
        [
            ("Memory", "memory grows"),
            ("Other", "service service service memory " + "filler " * 40),
            ("Service", "nothing else"),
        ]
    )
    scores = bm25.scores("memory")
    assert scores[0] > scores[1] > 0
    assert scores[2] == 0.0
    assert bm25.scores("service")[2] > 0
    assert bm25.scores("zebra") == [0.0, 0.0, 0.0]


def test_bm25_over_no_documents_scores_nothing() -> None:
    assert BM25([]).scores("anything") == []


# ---------- in-memory index ----------


async def test_index_upserts_replaces_filters_by_kind_and_fetches() -> None:
    index = InMemoryIndex()
    await index.upsert(
        [doc("a", "disk full"), doc("b", "disk slow", kind="incident")], [[1.0, 0.0], [0.6, 0.8]]
    )
    await index.upsert([doc("a", "disk full again")], [[0.0, 1.0]])
    assert len(index) == 2
    assert [s.id for s in await index.vector_search([0.0, 1.0], 5)] == ["a", "b"]
    assert [s.id for s in await index.vector_search([0.0, 1.0], 5, kind="incident")] == ["b"]
    assert [s.id for s in await index.keyword_search("disk", 5, kind="runbook")] == ["a"]
    assert await index.keyword_search("zebra", 5) == []
    fetched = await index.fetch(["a", "missing"])
    assert list(fetched) == ["a"]
    assert fetched["a"].title == "disk full again"


async def test_every_document_needs_a_vector() -> None:
    with pytest.raises(ValueError, match="exactly one vector"):
        await InMemoryIndex().upsert([doc("a", "x")], [])


def test_documents_need_an_id_and_a_kind() -> None:
    with pytest.raises(ValueError, match="needs an id and a kind"):
        Document("", "runbook", "t", "x")


# ---------- reranker ----------


def test_window_is_the_shortest_span_holding_every_word() -> None:
    assert _window([[0, 9], [4, 10]]) == 2
    assert _window([[3]]) == 1
    assert _window([[1], []]) is None
    assert _window([]) is None


async def test_reranker_prefers_full_close_matches_in_the_title() -> None:
    reranker = LexicalReranker()
    documents = [
        doc("far", "Notes", "memory is fine. " + "word " * 30 + "orders are fine"),
        doc("close", "Orders memory growth", "orders memory keeps growing"),
        doc("none", "Payments", "fees and config"),
    ]
    far, close, none = await reranker.score("orders memory growth", documents)
    assert close > far > none == 0.0
    assert close <= 1.0


async def test_reranker_scores_nothing_for_an_empty_query_or_no_documents() -> None:
    reranker = LexicalReranker()
    assert await reranker.score("the and", [doc("a", "x")]) == [0.0]
    assert await reranker.score("memory", []) == []
    [single] = await reranker.score("memory", [doc("a", "memory")])
    assert single > 0


# ---------- hybrid retriever ----------


class FixedReranker:
    """Scores documents by a fixed table, to check the retriever reorders by it."""

    def __init__(self, scores: dict[str, float]) -> None:
        self.scores = scores
        self.seen: list[list[str]] = []

    async def score(self, query: str, documents: Sequence[Document]) -> list[float]:
        self.seen.append([d.id for d in documents])
        return [self.scores.get(d.id, 0.0) for d in documents]


CORPUS = [
    doc("rb-memory", "Memory keeps growing", "resident memory grows until the container is killed"),
    doc("rb-latency", "A service is slow", "p95 latency above 500 ms"),
    doc("rb-config", "A bad configuration value", "a setting was changed and errors started"),
    doc("inc-1", "MemoryGrowth on orders", "cache never evicted", kind="incident"),
]


async def retriever(reranker: Reranker | None = None, candidates: int = 20) -> HybridRetriever:
    r = HybridRetriever(InMemoryIndex(), HashingEmbedder(), reranker, candidates=candidates)
    await r.add(CORPUS)
    await r.add([])
    return r


async def test_each_mode_finds_the_matching_document_first() -> None:
    r = await retriever(LexicalReranker())
    for mode in ("vector", "keyword", "hybrid"):
        found = await r.search("memory keeps growing", 2, mode=mode)
        assert found[0].document.id == "rb-memory", mode


async def test_hybrid_records_both_ranks_and_reranks_the_fused_candidates() -> None:
    reranker = FixedReranker({"rb-config": 0.9})
    r = await retriever(reranker)
    found = await r.search("memory growing", 3)
    assert found[0].document.id == "rb-config"
    assert found[0].score == 0.9
    assert reranker.seen
    assert "rb-memory" in reranker.seen[0]
    memory = next(x for x in found if x.document.id == "rb-memory")
    assert memory.vector_rank == 1
    assert memory.keyword_rank == 1


async def test_rerank_can_be_switched_off_and_kinds_filtered() -> None:
    reranker = FixedReranker({"rb-config": 0.9})
    r = await retriever(reranker)
    plain = await r.search("memory growing", 3, rerank=False)
    assert plain[0].document.id == "rb-memory"
    assert reranker.seen == []
    incidents = await r.search("memory growing", 5, kind="incident")
    assert [x.document.id for x in incidents] == ["inc-1"]


async def test_one_search_alone_reports_only_its_own_rank() -> None:
    r = await retriever()
    [first] = await r.search("latency", 1, mode="keyword")
    assert (first.document.id, first.keyword_rank, first.vector_rank) == ("rb-latency", 1, None)
    [first] = await r.search("latency", 1, mode="vector")
    assert first.keyword_rank is None
    assert first.vector_rank == 1


async def test_candidates_cap_what_the_reranker_sees() -> None:
    reranker = FixedReranker({})
    r = await retriever(reranker, candidates=2)
    await r.search("memory latency configuration", 5)
    assert len(reranker.seen[0]) == 2


async def test_blank_queries_find_nothing_and_bad_limits_are_refused() -> None:
    r = await retriever()
    assert await r.search("   ", 5) == []
    assert await r.search("the and of", 5) == []
    with pytest.raises(ValueError, match="limit must be at least 1"):
        await r.search("memory", 0)
    with pytest.raises(ValueError, match="candidates must be at least 1"):
        HybridRetriever(InMemoryIndex(), HashingEmbedder(), candidates=0)


class ForgetfulIndex(InMemoryIndex):
    """Fetch loses a document, as a concurrent delete would."""

    async def fetch(self, ids: Sequence[str]) -> dict[str, Document]:
        found = await super().fetch(ids)
        found.pop("rb-memory", None)
        return found


async def test_documents_gone_between_search_and_fetch_are_skipped() -> None:
    r = HybridRetriever(ForgetfulIndex(), HashingEmbedder(), LexicalReranker())
    await r.add(CORPUS)
    found = await r.search("memory keeps growing", 5)
    assert "rb-memory" not in [x.document.id for x in found]
    assert found


def test_scored_is_a_plain_value() -> None:
    assert Scored("a", 1.0) == Scored("a", 1.0)
