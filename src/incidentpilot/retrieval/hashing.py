"""A dependency-free embedder: feature hashing of words, word pairs and letter trigrams.

It is not a language model, so it does not know that "OOM" and "out of memory" mean the same.
It is deterministic, fast and needs no download, which makes it the default and the test
double. A sentence-embedding model plugs in behind the same ``Embedder`` port (ADR-0019).
"""

from __future__ import annotations

import hashlib
import itertools
import math
from collections.abc import Sequence

from incidentpilot.retrieval.text import terms

_WEIGHTS = {"w": 1.0, "p": 0.5, "t": 0.25}


def _bucket(feature: str, dimension: int) -> tuple[int, float]:
    digest = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
    return digest % dimension, 1.0 if digest >> 63 else -1.0


class HashingEmbedder:
    """Signed feature hashing into ``dimension`` buckets, scaled to unit length."""

    def __init__(self, dimension: int = 256) -> None:
        if dimension < 8:
            msg = f"dimension must be at least 8, got {dimension}"
            raise ValueError(msg)
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_one(self, text: str) -> list[float]:
        words = terms(text)
        features = [("w", w) for w in words]
        features += [("p", f"{a} {b}") for a, b in itertools.pairwise(words)]
        features += [("t", f"#{w}#"[i : i + 3]) for w in words for i in range(len(w))]
        vector = [0.0] * self._dimension
        for kind, feature in features:
            index, sign = _bucket(f"{kind}:{feature}", self._dimension)
            vector[index] += sign * _WEIGHTS[kind]
        norm = math.sqrt(sum(x * x for x in vector))
        return [x / norm for x in vector] if norm else vector

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_one(text) for text in texts]
