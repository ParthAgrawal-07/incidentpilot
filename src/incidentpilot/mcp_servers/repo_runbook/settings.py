"""Where the repository and runbooks are, and how much one tool call may return."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RepoLimits(BaseModel):
    """Caps that keep tool results small enough for an LLM prompt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_commits: int = Field(default=20, ge=1, description="Commits per recent_commits call.")
    max_since_days: float = Field(default=90.0, gt=0, description="Oldest 'since' accepted.")
    max_hunks: int = Field(default=30, ge=1, description="Diff hunks per show_diff call.")
    max_hunk_lines: int = Field(default=80, ge=5, description="Lines kept per diff hunk.")
    max_matches: int = Field(default=40, ge=1, description="Code matches per search_code call.")
    context_lines: int = Field(default=2, ge=0, le=10, description="Lines around a code match.")
    max_line_chars: int = Field(default=300, ge=20, description="Characters kept per line.")
    max_file_bytes: int = Field(default=1_000_000, ge=1, description="Larger files are skipped.")
    max_runbook_hits: int = Field(default=5, ge=1, description="Sections per search_runbooks.")
    max_section_chars: int = Field(default=1500, ge=100, description="Characters per section.")
    git_timeout_s: float = Field(default=10.0, gt=0, description="Longest one git command runs.")


class RepoSettings(BaseSettings):
    """Process configuration from INCIDENTPILOT_REPO_* environment variables.

    ``root`` is a git checkout. The tools only read inside ``code_dir`` and ``runbooks_dir``,
    both relative to it.
    """

    model_config = SettingsConfigDict(env_prefix="INCIDENTPILOT_REPO_", extra="ignore")

    root: Path = Path()
    code_dir: str = "demo"
    services_dir: str = "demo/services"
    shared_dirs: tuple[str, ...] = ("demo/common",)
    runbooks_dir: str = "runbooks"
    runbook_search: Literal["hybrid", "keyword"] = "hybrid"
    """hybrid: vector and keyword search, fused and reranked (IP-18); keyword: IP-10 search."""
    limits: RepoLimits = RepoLimits()
