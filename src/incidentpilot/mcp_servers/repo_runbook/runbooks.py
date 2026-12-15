"""Runbooks split into sections, and a keyword search over them behind a small interface.

IP-18 swaps the keyword search for a better one without touching the server: anything with a
``search(query, limit)`` method that returns scored sections will do.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_WORD = re.compile(r"[a-z0-9_]+")
_STOP = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "for", "from", "has", "in",
        "is", "it", "its", "of", "on", "or", "that", "the", "this", "to", "was", "with",
    }
)  # fmt: skip


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if len(w) > 1 and w not in _STOP]


def anchor(heading: str) -> str:
    return "-".join(words(heading)) or "section"


@dataclass(frozen=True)
class Section:
    runbook_id: str
    title: str
    category: str
    alerts: tuple[str, ...]
    heading: str
    anchor: str
    text: str


@dataclass(frozen=True)
class Hit:
    section: Section
    score: float


class RunbookFormatError(ValueError):
    """A runbook that does not follow runbooks/README.md."""


def parse_runbook(runbook_id: str, text: str) -> list[Section]:
    """Sections of one runbook: ``# Title``, ``Alerts:`` and ``Category:`` lines, ``## ...``."""
    lines = text.splitlines()
    if not lines or not lines[0].startswith("# "):
        msg = f"{runbook_id}: the first line must be '# <title>'"
        raise RunbookFormatError(msg)
    title = lines[0][2:].strip()
    meta: dict[str, str] = {}
    sections: list[tuple[str, list[str]]] = []
    for line in lines[1:]:
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
        elif ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip().lower()] = value.strip()
    if "category" not in meta or not sections:
        msg = f"{runbook_id}: needs a 'Category:' line and at least one '## ' section"
        raise RunbookFormatError(msg)
    alerts = tuple(a.strip() for a in meta.get("alerts", "").split(",") if a.strip())
    return [
        Section(
            runbook_id=runbook_id,
            title=title,
            category=meta["category"],
            alerts=alerts,
            heading=heading,
            anchor=anchor(heading),
            text="\n".join(body).strip(),
        )
        for heading, body in sections
    ]


def load_runbooks(directory: Path) -> list[Section]:
    """Every section of every runbook in a directory (README.md is not a runbook)."""
    sections: list[Section] = []
    for path in sorted(directory.glob("*.md")):
        if path.name.lower() != "readme.md":
            sections.extend(parse_runbook(path.stem, path.read_text(encoding="utf-8")))
    return sections


class RunbookSearch(Protocol):
    def search(self, query: str, limit: int) -> list[Hit]: ...


class KeywordRunbookSearch:
    """Scores sections by the query's words, weighting rare words more (inverse document
    frequency over sections): each use in the text counts once, a word in the title, heading,
    category or alert names counts three times. Ties keep runbook and section order."""

    def __init__(self, sections: list[Section]) -> None:
        self.sections = sections
        self._labels = [
            set(words(" ".join([s.title, s.heading, s.category, *s.alerts]))) for s in sections
        ]
        self._bodies = [words(s.text) for s in sections]
        seen: dict[str, int] = {}
        for labels, body in zip(self._labels, self._bodies, strict=True):
            for word in labels | set(body):
                seen[word] = seen.get(word, 0) + 1
        total = len(sections)
        self._weight = {w: math.log(1 + total / n) for w, n in seen.items()}

    @classmethod
    def from_dir(cls, directory: Path) -> KeywordRunbookSearch:
        return cls(load_runbooks(directory))

    def search(self, query: str, limit: int) -> list[Hit]:
        wanted = set(words(query))
        scored = []
        for order, section in enumerate(self.sections):
            labels, body = self._labels[order], self._bodies[order]
            score = sum(
                self._weight.get(w, 0.0) * (body.count(w) + 3 * (w in labels)) for w in wanted
            )
            if score > 0:
                scored.append((-score, order, Hit(section, round(score, 3))))
        scored.sort(key=lambda entry: (entry[0], entry[1]))
        return [hit for _, _, hit in scored[:limit]]
