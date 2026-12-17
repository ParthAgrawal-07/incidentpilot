"""Okapi BM25 over a fixed set of documents (Robertson and Zaragoza, 2009)."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from incidentpilot.retrieval.text import terms

TITLE_WEIGHT = 2
"""Title words count as if written this many times, as Postgres weights them higher too."""


class BM25:
    """Scores documents for a query: rare query words that appear often in a short document
    score highest. ``k1`` limits how much repeating a word helps; ``b`` how much length hurts."""

    def __init__(
        self, texts: Sequence[tuple[str, str]], *, k1: float = 1.2, b: float = 0.75
    ) -> None:
        self.k1, self.b = k1, b
        self._docs = [Counter(terms(title) * TITLE_WEIGHT + terms(text)) for title, text in texts]
        self._lengths = [sum(doc.values()) for doc in self._docs]
        self._average = (sum(self._lengths) / len(self._docs)) if self._docs else 0.0
        frequency: Counter[str] = Counter()
        for doc in self._docs:
            frequency.update(doc.keys())
        total = len(self._docs)
        self._idf = {w: math.log(1 + (total - n + 0.5) / (n + 0.5)) for w, n in frequency.items()}

    def scores(self, query: str) -> list[float]:
        """One score per document, in document order (0.0 when it shares no query word)."""
        wanted = set(terms(query))
        result = []
        for doc, length in zip(self._docs, self._lengths, strict=True):
            norm = self.k1 * (1 - self.b + self.b * length / self._average) if length else 0.0
            score = 0.0
            for word in wanted:
                count = doc.get(word, 0)
                if count:
                    score += self._idf[word] * count * (self.k1 + 1) / (count + norm)
            result.append(score)
        return result
