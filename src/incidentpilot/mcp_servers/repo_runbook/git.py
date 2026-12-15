"""Read-only git, run as a child process with a fixed argument list and no shell.

Nothing a caller passes is ever parsed by a shell, and nothing reaches git where it could be
read as an option: revisions are checked against a hex pattern and given after
``--end-of-options``, dates are formatted by us, and paths come after ``--``.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SHA = re.compile(r"^[0-9a-f]{7,40}$")
_FIELD = "\x1f"
_RECORD = "\x1e"
_FORMAT = f"--format={_RECORD}%H{_FIELD}%h{_FIELD}%an{_FIELD}%aI{_FIELD}%cI{_FIELD}%s"


class GitError(Exception):
    """git failed, timed out, or is missing."""


@dataclass(frozen=True)
class Commit:
    sha: str
    short_sha: str
    author: str
    authored_at: datetime
    committed_at: datetime
    subject: str
    files: tuple[str, ...]


def _parse_commits(output: str) -> list[Commit]:
    commits = []
    for record in output.split(_RECORD)[1:]:
        header, _, rest = record.partition("\n")
        sha, short, author, authored, committed, subject = header.split(_FIELD, 5)
        files = tuple(line for line in rest.splitlines() if line.strip())
        commits.append(
            Commit(
                sha=sha,
                short_sha=short,
                author=author,
                authored_at=datetime.fromisoformat(authored),
                committed_at=datetime.fromisoformat(committed),
                subject=subject,
                files=files,
            )
        )
    return commits


class GitRepo:
    """One git checkout, read through ``git`` subcommands."""

    def __init__(self, root: Path, timeout_s: float = 10.0) -> None:
        self.root = root
        self.timeout_s = timeout_s

    def run(self, *args: str) -> str:
        command = ["git", "-C", str(self.root), "--no-pager", "-c", "core.quotepath=off", *args]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
        try:
            done = subprocess.run(  # noqa: S603 - fixed argument list, never a shell
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                check=False,
                env=env,
            )
        except FileNotFoundError as exc:
            msg = "git is not installed"
            raise GitError(msg) from exc
        except subprocess.TimeoutExpired as exc:
            msg = f"git {args[0]} took longer than {self.timeout_s:g} s"
            raise GitError(msg) from exc
        if done.returncode != 0:
            detail = done.stderr.strip().splitlines()
            msg = f"git {args[0]} failed: {detail[0] if detail else f'exit {done.returncode}'}"
            raise GitError(msg)
        return done.stdout

    def log(self, since: datetime, paths: list[str], max_count: int) -> list[Commit]:
        """Commits since a time that touch any of the paths, newest first."""
        output = self.run(
            "log",
            f"--since={since.isoformat()}",
            f"--max-count={max_count}",
            "--name-only",
            _FORMAT,
            "--",
            *paths,
        )
        return _parse_commits(output)

    def resolve(self, revision: str) -> str:
        """The full sha of a commit given as 7 to 40 hex characters."""
        if not SHA.fullmatch(revision):
            msg = "a commit must be 7 to 40 lowercase hex characters"
            raise GitError(msg)
        try:
            return self.run(
                "rev-parse", "--verify", "--quiet", "--end-of-options", f"{revision}^{{commit}}"
            ).strip()
        except GitError as exc:
            msg = f"no commit {revision} in this repository"
            raise GitError(msg) from exc

    def show(self, sha: str, paths: list[str]) -> tuple[Commit, str]:
        """A commit and its patch, limited to the paths."""
        output = self.run(
            "show",
            "--no-color",
            "--no-ext-diff",
            "--unified=3",
            "--name-only",
            _FORMAT,
            "--end-of-options",
            sha,
            "--",
            *paths,
        )
        (commit,) = _parse_commits(output)
        patch = self.run(
            "show",
            "--no-color",
            "--no-ext-diff",
            "--unified=3",
            "--format=",
            "--patch",
            "--end-of-options",
            sha,
            "--",
            *paths,
        )
        return commit, patch
