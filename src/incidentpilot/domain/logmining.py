"""Log template mining (IP-26, ADR-0033): group log lines by the pattern that printed them.

A Drain-style parser (He et al., "Drain: An Online Log Parsing Approach with Fixed Depth Tree",
ICWS 2017), written here rather than taken from drain3 so every rule is visible and tested:

1. **Mask** values that are obviously variables (numbers, hex ids, UUIDs, IPs, the value of
   ``key=value``) as ``<*>``, so lines that differ only there start out identical.
2. **Route** each line through a fixed-depth tree: first by its number of tokens, then by its
   first ``depth - 2`` tokens (a token holding a digit routes as ``<*>``), so a line is only
   ever compared with lines that could share its template.
3. **Match** it against the groups in that leaf: similarity is the share of positions whose
   tokens are equal, with ``<*>`` matching nothing. At or above ``similarity`` it joins the most
   similar group, and every position where the two differ becomes ``<*>``; below, it starts a
   new group.

Each template keeps its count, its first and last time, and the ids of the lines it covers, so
an agent can be shown one line per pattern and still cite real log lines. Everything here is
pure: no I/O, no clock, no randomness.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

WILDCARD = "<*>"

_MASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
        ),
        WILDCARD,
    ),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), WILDCARD),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), WILDCARD),
    (re.compile(r"\b(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}\b"), WILDCARD),
    (re.compile(r"(?<=[=:])[^\s,;)\]}'\"]+"), WILDCARD),
    (
        re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?:ms|s|m|h|%|b|kb|mb|gb)?(?![\w.])", re.IGNORECASE),
        WILDCARD,
    ),
)
_TOKEN = re.compile(r"\S+")


def mask(line: str) -> str:
    """``line`` with its obvious variables replaced by ``<*>``."""
    for regex, replacement in _MASKS:
        line = regex.sub(replacement, line)
    return line


def tokens(line: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(mask(line)))


def similarity(template: Sequence[str], line: Sequence[str]) -> float:
    """Share of positions where the tokens are equal (a wildcard matches nothing)."""
    if len(template) != len(line):
        return 0.0
    if not template:
        return 1.0
    same = sum(1 for a, b in zip(template, line, strict=True) if a == b and a != WILDCARD)
    return same / len(template)


def merge(template: Sequence[str], line: Sequence[str]) -> tuple[str, ...]:
    """The template with every position where it and ``line`` differ made a wildcard."""
    return tuple(a if a == b else WILDCARD for a, b in zip(template, line, strict=True))


class LogLine(BaseModel):
    """One line to mine: its citation id, when it was logged and its text."""

    model_config = ConfigDict(frozen=True)

    id: str
    at: datetime
    text: str


class LogTemplate(BaseModel):
    """One pattern and the lines it covers, oldest first."""

    model_config = ConfigDict(frozen=True)

    template: str
    count: int = Field(ge=1)
    first_at: datetime
    last_at: datetime
    ids: tuple[str, ...] = Field(min_length=1)

    def examples(self, n: int = 2) -> tuple[str, ...]:
        """Up to ``n`` ids to cite: the first line, then the last, then those between."""
        if n <= 0:
            return ()
        picked = [self.ids[0]]
        if n > 1 and len(self.ids) > 1:
            picked.append(self.ids[-1])
        picked += self.ids[1:-1][: max(0, n - len(picked))]
        return tuple(picked)


@dataclass
class _Group:
    template: tuple[str, ...]
    order: int
    lines: list[LogLine] = field(default_factory=list)


@dataclass
class TemplateMiner:
    """Groups lines into templates. ``depth`` counts the length level and the leaf, as in Drain."""

    similarity: float = 0.5
    depth: int = 4
    max_children: int = 100
    _tree: dict[tuple[str, ...], list[_Group]] = field(default_factory=dict)
    _groups: int = 0

    def __post_init__(self) -> None:
        if not 0 < self.similarity <= 1:
            msg = "similarity must be in (0, 1]"
            raise ValueError(msg)
        if self.depth < 3:
            msg = "depth must be at least 3"
            raise ValueError(msg)

    def _route(self, toks: Sequence[str]) -> tuple[str, ...]:
        prefix = tuple(
            WILDCARD if any(c.isdigit() for c in t) else t for t in toks[: self.depth - 2]
        )
        return (str(len(toks)), *prefix)

    def add(self, line: LogLine) -> None:
        toks = tokens(line.text)
        leaf = self._tree.setdefault(self._route(toks), [])
        best: _Group | None = None
        best_score = -1.0
        for group in leaf:
            score = similarity(group.template, toks)
            if score > best_score:
                best, best_score = group, score
        if best is not None and best_score >= self.similarity:
            best.template = merge(best.template, toks)
            best.lines.append(line)
            return
        if best is not None and len(leaf) >= self.max_children:
            best.template = merge(best.template, toks)  # a full leaf folds into its best match
            best.lines.append(line)
            return
        leaf.append(_Group(template=toks, order=self._groups, lines=[line]))
        self._groups += 1

    def templates(self) -> list[LogTemplate]:
        """Every template, in the order its first line was added."""
        groups = sorted((g for leaf in self._tree.values() for g in leaf), key=lambda g: g.order)
        found: list[LogTemplate] = []
        for group in groups:
            ordered = sorted(group.lines, key=lambda line: line.at)
            found.append(
                LogTemplate(
                    template=" ".join(group.template),
                    count=len(group.lines),
                    first_at=ordered[0].at,
                    last_at=ordered[-1].at,
                    ids=tuple(line.id for line in ordered),
                )
            )
        return found


def mine(lines: Iterable[LogLine], similarity: float = 0.5) -> list[LogTemplate]:
    """Templates of ``lines``, in the order each template's first line appears."""
    miner = TemplateMiner(similarity=similarity)
    for line in lines:
        miner.add(line)
    return miner.templates()


__all__ = [
    "WILDCARD",
    "LogLine",
    "LogTemplate",
    "TemplateMiner",
    "mask",
    "merge",
    "mine",
    "similarity",
    "tokens",
]
