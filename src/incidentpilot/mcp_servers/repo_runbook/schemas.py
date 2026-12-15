"""What the repo/runbook tools return. Every item is citable (see ADR-0012)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from incidentpilot.mcp_servers.common import CitedItem, CitedResult


class CommitItem(CitedItem):
    """One commit. Cite it as ``commit:<full sha>``."""

    sha: str
    short_sha: str
    author: str
    authored_at: datetime
    subject: str
    files: list[str] = Field(description="Changed files inside the searched paths.")


class CommitsResult(CitedResult):
    items: list[CommitItem]
    service: str
    paths: list[str] = Field(description="Paths whose history was read.")


class DiffHunk(CitedItem):
    """One hunk of a commit's diff. Cite it as ``code:<path>@<short sha>#L<a>-L<b>``."""

    commit_sha: str
    path: str
    change: Literal["added", "modified", "deleted", "renamed"]
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    header: str = Field(description="Text after @@, often the enclosing function.")
    text: str = Field(description="The hunk's lines with their +, - or space prefix.")


class DiffResult(CitedResult):
    items: list[DiffHunk]
    commit: CommitItem


class CodeMatch(CitedItem):
    """Lines around a match in the working tree. Cite it as ``code:<path>#L<a>-L<b>``."""

    path: str
    start_line: int
    end_line: int
    match_lines: list[int]
    text: str = Field(description="The lines, each prefixed with its number.")


class CodeResult(CitedResult):
    items: list[CodeMatch]


class RunbookHit(CitedItem):
    """One runbook section. Cite it as ``runbook:<runbook id>#<section anchor>``."""

    runbook_id: str
    title: str
    category: str
    alerts: list[str]
    heading: str
    anchor: str
    text: str
    score: float


class RunbooksResult(CitedResult):
    items: list[RunbookHit]
