"""The Repo/Runbook MCP server: recent_commits, show_diff, search_code and search_runbooks.

Git runs as a child process with a fixed argument list (never a shell); file reads stay inside
the code and runbook directories. Citation ids are readable: a commit sha, a path with a line
range, or a runbook id with a section anchor.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal, cast

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from incidentpilot.mcp_servers.common import clip
from incidentpilot.mcp_servers.repo_runbook.code import CodeSearch, PathGlobError
from incidentpilot.mcp_servers.repo_runbook.diffs import parse_hunks
from incidentpilot.mcp_servers.repo_runbook.git import Commit, GitError, GitRepo
from incidentpilot.mcp_servers.repo_runbook.runbooks import (
    CachedRunbooks,
    HybridRunbookSearch,
    KeywordRunbookSearch,
    RunbookFormatError,
    RunbookSearch,
)
from incidentpilot.mcp_servers.repo_runbook.schemas import (
    CodeMatch,
    CodeResult,
    CommitItem,
    CommitsResult,
    DiffHunk,
    DiffResult,
    RunbookHit,
    RunbooksResult,
)
from incidentpilot.mcp_servers.repo_runbook.settings import RepoLimits, RepoSettings

SERVER_NAME = "incidentpilot-repo-runbook"
Change = Literal["added", "modified", "deleted", "renamed"]


@dataclass(frozen=True)
class RepoLayout:
    """Which directories the tools read, relative to the repository root."""

    code_dir: str
    services_dir: str
    shared_dirs: tuple[str, ...]

    def services(self, root: Path) -> list[str]:
        folder = root / self.services_dir
        return sorted(p.stem for p in folder.glob("*.py") if not p.stem.startswith("_"))


def commit_item(commit: Commit) -> CommitItem:
    return CommitItem(
        citation_id=f"commit:{commit.sha}",
        observed_at=commit.committed_at,
        summary=f"{commit.short_sha} {commit.subject} ({commit.author}, "
        f"{commit.authored_at.date().isoformat()})",
        sha=commit.sha,
        short_sha=commit.short_sha,
        author=commit.author,
        authored_at=commit.authored_at,
        subject=commit.subject,
        files=list(commit.files),
    )


def _numbered(start: int, lines: tuple[str, ...], max_chars: int) -> tuple[str, bool]:
    out, cut = [], False
    for n, line in enumerate(lines, start):
        text, clipped = clip(line, max_chars)
        cut = cut or clipped
        out.append(f"{n}: {text}")
    return "\n".join(out), cut


def build_server(
    root: Path,
    layout: RepoLayout,
    runbooks: Callable[[], RunbookSearch],
    limits: RepoLimits,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> MCPServer:
    """An MCP server over one git checkout and one runbook directory.

    ``runbooks`` is called on each search so edited runbooks are picked up without a restart.
    """
    server = MCPServer(
        SERVER_NAME,
        instructions=(
            "Read-only access to the demo services' git history and code, and to the runbooks. "
            "Cite items by their citation_id."
        ),
    )
    repo = GitRepo(root, limits.git_timeout_s)
    code = CodeSearch(root, layout.code_dir, limits.max_file_bytes)

    @server.tool()
    async def recent_commits(
        service: Annotated[str, Field(description="Service name, e.g. payments.")],
        since: Annotated[datetime, Field(description="ISO 8601 time with a timezone.")],
    ) -> CommitsResult:
        """Commits since a time that changed the service's code or the code all services share,
        newest first (at most max_commits)."""
        known = layout.services(root)
        if service not in known:
            msg = f"unknown service {service!r}; known services: {', '.join(known)}"
            raise ToolError(msg)
        if since.tzinfo is None:
            msg = "since must include a timezone, e.g. 2026-12-21T09:00:00Z"
            raise ToolError(msg)
        if now() - since > timedelta(days=limits.max_since_days):
            msg = f"since is more than {limits.max_since_days:g} days ago"
            raise ToolError(msg)
        paths = [f"{layout.services_dir}/{service}.py", *layout.shared_dirs]
        try:
            commits = await asyncio.to_thread(repo.log, since, paths, limits.max_commits + 1)
        except GitError as exc:
            raise ToolError(str(exc)) from exc
        return CommitsResult(
            source="git",
            query=f"commits to {service} since {since.isoformat()}",
            service=service,
            paths=paths,
            items=[commit_item(c) for c in commits[: limits.max_commits]],
            total=len(commits),
            truncated=len(commits) > limits.max_commits,
        )

    @server.tool()
    async def show_diff(
        commit: Annotated[str, Field(description="Commit sha, 7 to 40 lowercase hex characters.")],
    ) -> DiffResult:
        """A commit's changes to the demo code, one cited item per hunk (at most max_hunks)."""
        try:
            sha = await asyncio.to_thread(repo.resolve, commit)
            found, patch = await asyncio.to_thread(repo.show, sha, [layout.code_dir])
        except GitError as exc:
            raise ToolError(str(exc)) from exc
        hunks = parse_hunks(patch)
        items, cut = [], False
        for hunk in hunks[: limits.max_hunks]:
            deleted = hunk.change == "deleted"
            first = hunk.old_start if deleted else hunk.new_start
            count = hunk.old_lines if deleted else hunk.new_lines
            last = first + max(count, 1) - 1
            kept = hunk.lines[: limits.max_hunk_lines]
            clipped = [clip(line, limits.max_line_chars) for line in kept]
            cut = cut or len(kept) < len(hunk.lines) or any(c for _, c in clipped)
            items.append(
                DiffHunk(
                    citation_id=f"code:{hunk.path}@{found.short_sha}#L{first}-L{last}",
                    observed_at=found.committed_at,
                    summary=f"{hunk.change} {hunk.path} lines {first}-{last} in "
                    f"{found.short_sha} {hunk.header}".rstrip(),
                    commit_sha=found.sha,
                    path=hunk.path,
                    change=cast(Change, hunk.change),
                    old_start=hunk.old_start,
                    old_lines=hunk.old_lines,
                    new_start=hunk.new_start,
                    new_lines=hunk.new_lines,
                    header=hunk.header,
                    text="\n".join(text for text, _ in clipped),
                )
            )
        return DiffResult(
            source="git",
            query=f"diff of {found.sha} in {layout.code_dir}",
            commit=commit_item(found),
            items=items,
            total=len(hunks),
            truncated=cut or len(hunks) > limits.max_hunks,
        )

    @server.tool()
    async def search_code(
        query: Annotated[
            str, Field(min_length=2, max_length=200, description="Literal text, any case.")
        ],
        path_glob: Annotated[
            str, Field(description="Pattern relative to the code directory; * crosses folders.")
        ] = "*.py",
    ) -> CodeResult:
        """Find literal text in the demo code (working tree), with a few lines around each
        match (at most max_matches)."""
        try:
            found = await asyncio.to_thread(code.search, query, path_glob, limits.context_lines)
        except PathGlobError as exc:
            raise ToolError(str(exc)) from exc
        observed = now()
        items, cut = [], False
        for match in found[: limits.max_matches]:
            text, clipped = _numbered(match.start_line, match.lines, limits.max_line_chars)
            cut = cut or clipped
            first_hit = match.lines[match.match_lines[0] - match.start_line].strip()
            items.append(
                CodeMatch(
                    citation_id=f"code:{match.path}#L{match.start_line}-L{match.end_line}",
                    observed_at=observed,
                    summary=f"{match.path}:{match.match_lines[0]}: "
                    f"{clip(first_hit, limits.max_line_chars)[0]}",
                    path=match.path,
                    start_line=match.start_line,
                    end_line=match.end_line,
                    match_lines=list(match.match_lines),
                    text=text,
                )
            )
        return CodeResult(
            source="code",
            query=f"{query!r} in {layout.code_dir}/{path_glob}",
            items=items,
            total=len(found),
            truncated=cut or len(found) > limits.max_matches,
        )

    @server.tool()
    async def search_runbooks(
        query: Annotated[
            str, Field(min_length=2, max_length=300, description="Words, an alert or a symptom.")
        ],
    ) -> RunbooksResult:
        """Find runbook sections by meaning and keywords, best first (at most max_runbook_hits)."""
        try:
            index = await asyncio.to_thread(runbooks)
        except (OSError, RunbookFormatError) as exc:
            raise ToolError(f"runbooks could not be read: {exc}") from exc
        hits = await index.search(query, limits.max_runbook_hits + 1)
        observed = now()
        items, cut = [], False
        for hit in hits[: limits.max_runbook_hits]:
            section = hit.section
            text, clipped = clip(section.text, limits.max_section_chars)
            cut = cut or clipped
            items.append(
                RunbookHit(
                    citation_id=f"runbook:{section.runbook_id}#{section.anchor}",
                    observed_at=observed,
                    summary=f"{section.title}: {section.heading}",
                    runbook_id=section.runbook_id,
                    title=section.title,
                    category=section.category,
                    alerts=list(section.alerts),
                    heading=section.heading,
                    anchor=section.anchor,
                    text=text,
                    score=hit.score,
                )
            )
        return RunbooksResult(
            source="runbooks",
            query=query,
            items=items,
            total=len(hits),
            truncated=cut or len(hits) > limits.max_runbook_hits,
        )

    return server


def from_settings(settings: RepoSettings) -> MCPServer:
    """The server as configured by INCIDENTPILOT_REPO_* settings."""
    root = settings.root.resolve()
    layout = RepoLayout(settings.code_dir, settings.services_dir, settings.shared_dirs)
    runbook_dir = root / settings.runbooks_dir
    search = HybridRunbookSearch if settings.runbook_search == "hybrid" else KeywordRunbookSearch
    return build_server(root, layout, CachedRunbooks(runbook_dir, search), settings.limits)
