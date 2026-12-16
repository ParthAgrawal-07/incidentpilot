"""Split a unified diff into hunks that can be cited one by one."""

from __future__ import annotations

import re
from dataclasses import dataclass

_FILE = re.compile(r"^diff --git a/(?P<old>.+) b/(?P<new>.+)$")
_HUNK = re.compile(r"^@@ -(?P<os>\d+)(?:,(?P<ol>\d+))? \+(?P<ns>\d+)(?:,(?P<nl>\d+))? @@(?P<h>.*)$")


@dataclass(frozen=True)
class Hunk:
    path: str
    change: str
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    header: str
    lines: tuple[str, ...]


def parse_hunks(patch: str) -> list[Hunk]:
    """Every hunk of a ``git show --patch`` output, in order."""
    hunks: list[Hunk] = []
    path = ""
    change = "modified"
    current: dict[str, int | str] | None = None
    body: list[str] = []

    def close() -> None:
        if current is not None:
            hunks.append(
                Hunk(
                    path=path,
                    change=change,
                    old_start=int(current["os"]),
                    old_lines=int(current["ol"]),
                    new_start=int(current["ns"]),
                    new_lines=int(current["nl"]),
                    header=str(current["h"]).strip(),
                    lines=tuple(body),
                )
            )

    for line in patch.splitlines():
        file_match = _FILE.match(line)
        if file_match:
            close()
            current, body = None, []
            path, change = file_match["new"], "modified"
            continue
        if current is None:
            if line.startswith("new file mode"):
                change = "added"
            elif line.startswith("deleted file mode"):
                change = "deleted"
            elif line.startswith("rename from"):
                change = "renamed"
        hunk_match = _HUNK.match(line)
        if hunk_match:
            close()
            body = []
            current = {
                "os": hunk_match["os"],
                "ol": hunk_match["ol"] or "1",
                "ns": hunk_match["ns"],
                "nl": hunk_match["nl"] or "1",
                "h": hunk_match["h"],
            }
            continue
        if current is not None and line[:1] in {" ", "+", "-", "\\"}:
            body.append(line)
    close()
    return hunks
