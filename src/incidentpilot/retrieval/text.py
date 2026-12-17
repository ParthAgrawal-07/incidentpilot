"""Words for search: CamelCase split, lower case, split on anything that is not a letter or
digit, common words dropped and a light suffix stemmer, so "timeouts", "timed out" and
"timeout" meet, and the alert "MemoryGrowth" meets "memory growth"."""

from __future__ import annotations

import re

_WORD = re.compile(r"[a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "does", "for",
        "from", "has", "have", "how", "if", "in", "into", "is", "it", "its", "no", "not", "of",
        "on", "or", "so", "than", "that", "the", "then", "there", "this", "to", "was", "were",
        "what", "when", "which", "while", "why", "with", "you", "your",
    }
)  # fmt: skip
_SUFFIXES = ("ing", "ies", "es", "ed", "s")


def stem(word: str) -> str:
    """Drop one common English suffix when at least four letters stay ("errors" -> "error")."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            base = word[: -len(suffix)]
            return base + "y" if suffix == "ies" else base
    return word


def terms(text: str) -> list[str]:
    """The search terms of a text, in order, repeats kept."""
    words = _WORD.findall(_CAMEL.sub(" ", text).lower())
    return [stem(w) for w in words if len(w) > 1 and w not in STOPWORDS]
