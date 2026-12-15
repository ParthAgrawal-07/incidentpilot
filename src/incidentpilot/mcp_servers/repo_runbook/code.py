"""Literal, case-insensitive search over the files in one directory of the repository."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SKIPPED_DIRS = frozenset({".git", "__pycache__", ".venv", "node_modules", ".mypy_cache"})


class PathGlobError(ValueError):
    """A path pattern that could point outside the searched directory."""


@dataclass(frozen=True)
class Match:
    path: str
    start_line: int
    end_line: int
    match_lines: tuple[int, ...]
    lines: tuple[str, ...]


def check_glob(path_glob: str) -> str:
    """The pattern, if it stays inside the searched directory."""
    pure = PurePosixPath(path_glob)
    if (
        not path_glob
        or pure.is_absolute()
        or ".." in pure.parts
        or "\\" in path_glob
        or "\x00" in path_glob
    ):
        msg = "path_glob must be a relative pattern inside the code directory, e.g. services/*.py"
        raise PathGlobError(msg)
    return path_glob


class CodeSearch:
    """Searches files under ``root/code_dir``; paths in results are relative to ``root``."""

    def __init__(self, root: Path, code_dir: str, max_file_bytes: int) -> None:
        self.root = root.resolve()
        self.base = (self.root / code_dir).resolve()
        self.max_file_bytes = max_file_bytes

    def _files(self, path_glob: str) -> list[Path]:
        found = []
        for path in sorted(self.base.rglob("*")):
            relative = path.relative_to(self.base)
            if any(part in SKIPPED_DIRS for part in relative.parts) or not path.is_file():
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(self.base):
                continue
            if fnmatch.fnmatchcase(relative.as_posix(), path_glob):
                found.append(path)
        return found

    def search(self, query: str, path_glob: str, context: int) -> list[Match]:
        """Every place the query appears, with ``context`` lines around it; overlaps merge."""
        needle = query.casefold()
        matches: list[Match] = []
        for path in self._files(check_glob(path_glob)):
            if path.stat().st_size > self.max_file_bytes:
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            hits = [n for n, line in enumerate(lines, 1) if needle in line.casefold()]
            groups: list[list[int]] = []
            for n in hits:
                if groups and n - context <= groups[-1][-1] + context + 1:
                    groups[-1].append(n)
                else:
                    groups.append([n])
            relative = path.relative_to(self.root).as_posix()
            for group in groups:
                start = max(1, group[0] - context)
                end = min(len(lines), group[-1] + context)
                matches.append(
                    Match(
                        path=relative,
                        start_line=start,
                        end_line=end,
                        match_lines=tuple(group),
                        lines=tuple(lines[start - 1 : end]),
                    )
                )
        return matches
