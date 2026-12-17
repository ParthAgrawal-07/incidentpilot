"""Reciprocal rank fusion (Cormack, Clarke and Buettcher, 2009)."""

from __future__ import annotations

from collections.abc import Sequence

from incidentpilot.retrieval.model import Scored

DEFAULT_K = 60
"""The constant from the paper: it damps the gap between the first few ranks."""


def reciprocal_rank_fusion(rankings: Sequence[Sequence[str]], k: int = DEFAULT_K) -> list[Scored]:
    """Fuse ranked id lists: each id scores ``sum(1 / (k + rank))`` over the lists it is in.

    Only ranks count, not the searches' own scores, so a cosine similarity and a text-search
    rank can be combined without scaling either. Ties keep the order of first appearance.
    """
    if k < 1:
        msg = f"k must be at least 1, got {k}"
        raise ValueError(msg)
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(dict.fromkeys(ranking), start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    order = {doc_id: i for i, doc_id in enumerate(scores)}
    ranked = sorted(scores.items(), key=lambda item: (-item[1], order[item[0]]))
    return [Scored(doc_id, score) for doc_id, score in ranked]
