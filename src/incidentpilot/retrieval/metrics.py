"""Retrieval quality for a labelled query: Recall@k and NDCG@k with graded relevance."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence


def _check(k: int) -> None:
    if k < 1:
        msg = f"k must be at least 1, got {k}"
        raise ValueError(msg)


def recall_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    """The share of relevant documents (grade above 0) found in the top k."""
    _check(k)
    wanted = {doc_id for doc_id, grade in relevant.items() if grade > 0}
    if not wanted:
        msg = "a labelled query needs at least one relevant document"
        raise ValueError(msg)
    return len(wanted & set(ranked[:k])) / len(wanted)


def _dcg(grades: Sequence[int]) -> float:
    return float(sum((2**grade - 1) / math.log2(rank + 2) for rank, grade in enumerate(grades)))


def ndcg_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    """Normalised discounted cumulative gain: 1.0 when the top k are the best documents in the
    best order. A grade-2 document counts three times a grade-1 one (gain ``2**grade - 1``)."""
    _check(k)
    ideal = _dcg(sorted((g for g in relevant.values() if g > 0), reverse=True)[:k])
    if ideal == 0:
        msg = "a labelled query needs at least one relevant document"
        raise ValueError(msg)
    return _dcg([relevant.get(doc_id, 0) for doc_id in ranked[:k]]) / ideal
