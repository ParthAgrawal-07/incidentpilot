"""Runbooks split into sections, and two searches over them behind a small interface.

``HybridRunbookSearch`` (IP-18, ADR-0019, the default) runs vector and keyword search, fuses
them and reranks the top candidates. ``KeywordRunbookSearch`` is the IP-10 search, kept as a
fallback. Anything with an async ``search(query, limit)`` that returns scored sections will do.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from incidentpilot.retrieval import (
    Document,
    HashingEmbedder,
    HybridRetriever,
    InMemoryIndex,
    LexicalReranker,
)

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


def section_id(section: Section) -> str:
    """The citation id of a section, and its document id in the retrieval index."""
    return f"runbook:{section.runbook_id}#{section.anchor}"


def section_document(section: Section) -> Document:
    """A section as a retrieval document: alerts and category are searchable with the text."""
    labels = f"Alerts: {', '.join(section.alerts)}. Category: {section.category}."
    return Document(
        id=section_id(section),
        kind="runbook",
        title=f"{section.title}: {section.heading}",
        text=f"{labels}\n{section.text}",
        metadata={"runbook_id": section.runbook_id, "anchor": section.anchor},
    )


class RunbookSearch(Protocol):
    async def search(self, query: str, limit: int) -> list[Hit]: ...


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

    async def search(self, query: str, limit: int) -> list[Hit]:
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


class HybridRunbookSearch:
    """Hybrid search over runbook sections, held in memory (a few dozen sections).

    The index is built on the first search. Scores are the reranker's, between 0 and 1.
    """

    def __init__(self, sections: list[Section], retriever: HybridRetriever | None = None) -> None:
        self.sections = sections
        self._by_id = {section_id(s): s for s in sections}
        self._retriever = retriever or HybridRetriever(
            InMemoryIndex(), HashingEmbedder(), LexicalReranker()
        )
        self._built = False

    @classmethod
    def from_dir(cls, directory: Path) -> HybridRunbookSearch:
        return cls(load_runbooks(directory))

    async def search(self, query: str, limit: int) -> list[Hit]:
        if not self._built:
            await self._retriever.add([section_document(s) for s in self.sections])
            self._built = True
        found = await self._retriever.search(query, limit, kind="runbook")
        return [
            Hit(self._by_id[r.document.id], round(r.score, 3))
            for r in found
            if r.document.id in self._by_id
        ]


class CachedRunbooks:
    """Builds a search over a runbook directory, again only when a file there changed."""

    def __init__(self, directory: Path, build: type[HybridRunbookSearch | KeywordRunbookSearch]):
        self.directory = directory
        self._build = build
        self._key: tuple[tuple[str, int, int], ...] | None = None
        self._search: RunbookSearch | None = None

    def __call__(self) -> RunbookSearch:
        key = tuple(
            (p.name, p.stat().st_mtime_ns, p.stat().st_size)
            for p in sorted(self.directory.glob("*.md"))
        )
        if self._search is None or key != self._key:
            self._search, self._key = self._build.from_dir(self.directory), key
        return self._search
