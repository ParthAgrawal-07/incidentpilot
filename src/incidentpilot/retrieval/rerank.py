"""A lexical pairwise reranker: the default stand-in for a cross-encoder.

A cross-encoder reads the query and one document together and scores the pair. This one does
the same with word statistics instead of a model: how many of the query's words the document
covers (rarer words count more), whether they appear in the title, whether the query's word
pairs appear as pairs, and how close together the matches sit. A model such as
``cross-encoder/ms-marco-MiniLM-L-6-v2`` plugs in behind the ``Reranker`` port (ADR-0019).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

from incidentpilot.retrieval.model import Document
from incidentpilot.retrieval.text import terms


def _window(positions: list[list[int]]) -> int | None:
    """The shortest span of text that holds one position of every list, or None."""
    if not positions or any(not p for p in positions):
        return None
    events = sorted((p, i) for i, plist in enumerate(positions) for p in plist)
    need, start = len(positions), 0
    have: dict[int, int] = {}
    best: int | None = None
    for pos, which in events:
        have[which] = have.get(which, 0) + 1
        while len(have) == need:
            span = pos - events[start][0] + 1
            best = span if best is None else min(best, span)
            first = events[start][1]
            have[first] -= 1
            if not have[first]:
                del have[first]
            start += 1
    return best


class LexicalReranker:
    """Scores (query, document) pairs; weights sum to at most 1.0 for a perfect match."""

    def __init__(
        self,
        *,
        coverage: float = 0.5,
        title: float = 0.2,
        pairs: float = 0.15,
        proximity: float = 0.15,
    ) -> None:
        self._weights = (coverage, title, pairs, proximity)

    async def score(self, query: str, documents: Sequence[Document]) -> list[float]:
        wanted = list(dict.fromkeys(terms(query)))
        if not wanted or not documents:
            return [0.0 for _ in documents]
        bodies = [terms(d.content) for d in documents]
        seen = {w: sum(w in set(b) for b in bodies) for w in wanted}
        weight = {w: math.log(1 + len(documents) / (1 + seen[w])) + 0.1 for w in wanted}
        total = sum(weight.values())
        query_pairs = set(itertools.pairwise(wanted))
        return [
            self._pair(wanted, weight, total, query_pairs, doc, body)
            for doc, body in zip(documents, bodies, strict=True)
        ]

    def _pair(
        self,
        wanted: list[str],
        weight: dict[str, float],
        total: float,
        query_pairs: set[tuple[str, str]],
        document: Document,
        body: list[str],
    ) -> float:
        c_w, t_w, p_w, x_w = self._weights
        present = set(body)
        found = [w for w in wanted if w in present]
        coverage = sum(weight[w] for w in found) / total
        title_words = set(terms(document.title))
        title = sum(weight[w] for w in wanted if w in title_words) / total
        pairs = (
            len(query_pairs & set(itertools.pairwise(body))) / len(query_pairs)
            if query_pairs
            else 0.0
        )
        proximity = 0.0
        if len(found) > 1:
            span = _window([[i for i, t in enumerate(body) if t == w] for w in found])
            proximity = len(found) / span if span else 0.0
        return c_w * coverage + t_w * title + p_w * pairs + x_w * min(proximity, 1.0)
