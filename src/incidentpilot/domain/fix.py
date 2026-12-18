"""Fix proposals, patches, sandbox results and human approval (IP-16, ADR-0017).

Everything here is pure: parsing and applying a unified diff to an in-memory snapshot of
files, the limits a patch must respect, and the records a run keeps about a proposed fix and
the human decision on it. Nothing here runs code, touches git or calls GitHub.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from incidentpilot.domain.findings import RootCauseCategory

FIX_ACTION = "fix"
FIXABLE_CATEGORIES: frozenset[RootCauseCategory] = frozenset({RootCauseCategory.CODE_CHANGE})
"""Only code-caused incidents get a patch; config, capacity or network faults do not."""

MAX_DIFF_CHARS = 20_000
MAX_PATCHED_FILES = 5
MAX_OUTPUT_CHARS = 8_000


class PatchError(ValueError):
    """The diff is malformed, too big, touches a file it may not, or does not apply."""


# ---- records -------------------------------------------------------------------------------


class FixProposal(BaseModel):
    """A patch the fix agent proposes, as a unified diff, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str = Field(min_length=1)
    diff: str = Field(min_length=1, max_length=MAX_DIFF_CHARS)
    rationale: str = Field(min_length=1)
    files: tuple[str, ...] = Field(min_length=1, description="Files the diff changes.")


class FixDraft(BaseModel):
    """What the model answers when asked for a fix (the fix agent's LLM schema)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    diff: str = Field(min_length=1, max_length=MAX_DIFF_CHARS)
    rationale: str = Field(min_length=1, max_length=2000)


def fix_step_id(critic_step_id: str) -> str:
    """The id of the fix step the critic adds after its final round."""
    return f"{critic_step_id[:56]}-fix"


class SandboxLimits(BaseModel):
    """How tightly a sandbox run is boxed in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_s: float = Field(default=120.0, gt=0, le=600)
    cpus: float = Field(default=1.0, gt=0, le=4)
    memory_mb: int = Field(default=512, ge=64, le=4096)
    pids: int = Field(default=128, ge=16, le=1024)
    workdir_mb: int = Field(default=64, ge=8, le=512)


class SandboxJob(BaseModel):
    """Files to put in a fresh sandbox and the command that tests them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: dict[str, str]
    command: tuple[str, ...] = Field(min_length=1)
    limits: SandboxLimits = SandboxLimits()


class SandboxResult(BaseModel):
    """What happened when the tests ran in the sandbox."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    passed: bool
    exit_code: int | None = Field(description="None when the run was killed or never started.")
    output: str = Field(default="", max_length=MAX_OUTPUT_CHARS + 100)
    timed_out: bool = False
    out_of_memory: bool = False
    duration_s: float = Field(default=0.0, ge=0)


class Workspace(BaseModel):
    """A snapshot of the code a fix may change, and how to test it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str
    files: dict[str, str] = Field(description="Every file the tests need, by repo path.")
    editable: tuple[str, ...] = Field(min_length=1, description="Paths a patch may change.")
    shown: tuple[str, ...] = Field(min_length=1, description="Paths shown to the model.")
    test_command: tuple[str, ...] = Field(min_length=1)

    def digest(self, diff: str) -> str:
        """Bind approval to the sandbox inputs and patch, independent of key order."""
        content = json.dumps([self.model_dump(mode="json"), diff], sort_keys=True)
        return hashlib.sha256(content.encode()).hexdigest()


class ChangeRequestKind(StrEnum):
    GITHUB_PR = "github_pr"
    LOCAL_BRANCH = "local_branch"


class ChangeRequest(BaseModel):
    """Where an approved fix went: a pull request, or a branch in a local checkout."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ChangeRequestKind
    branch: str
    commit: str | None = None
    url: str | None = None


class Decision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class Approval(BaseModel):
    """A person's decision on a proposed fix. Only the API's approve/reject routes make one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Decision
    approver: str = Field(min_length=1, max_length=100)
    comment: str | None = Field(default=None, max_length=2000)
    decided_at: datetime
    step_id: str
    change_request: ChangeRequest | None = None


@dataclass(frozen=True)
class ChangeRequestInput:
    """What a ChangeRequestPort needs to open a branch or pull request for an approved fix."""

    run_id: UUID
    proposal: FixProposal
    approver: str
    comment: str | None
    base_files: Mapping[str, str]
    patched_files: Mapping[str, str]
    tested_digest: str | None = None

    @property
    def branch(self) -> str:
        return branch_name(self.run_id)


def branch_name(run_id: UUID) -> str:
    """The branch an approved fix for this run goes on; the same every time (idempotent)."""
    return f"incidentpilot/fix-{run_id.hex[:12]}"


def is_fixable(category: RootCauseCategory | None) -> bool:
    return category in FIXABLE_CATEGORIES


def truncate_output(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    """Keep the end of long output (where pytest prints its summary)."""
    if len(text) <= limit:
        return text
    return f"[... {len(text) - limit} characters cut ...]\n" + text[-limit:]


# ---- unified diffs -------------------------------------------------------------------------

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_NO_NEWLINE = "\\ No newline at end of file"


@dataclass(frozen=True)
class _Hunk:
    old_start: int
    old: tuple[str, ...]
    new: tuple[str, ...]
    new_ends_without_newline: bool


@dataclass(frozen=True)
class FilePatch:
    path: str
    new_file: bool
    hunks: tuple[_Hunk, ...]


def _clean_path(raw: str, prefix: str) -> str | None:
    name = raw.split("\t", 1)[0].strip()
    if name == "/dev/null":
        return None
    if name.startswith(prefix):
        name = name[len(prefix) :]
    return name


def _check_path(path: str) -> str:
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if not parts or path.startswith("/") or ".." in parts or "\\" in path:
        msg = f"patch path {path!r} must be a relative path inside the repository"
        raise PatchError(msg)
    return "/".join(parts)


def parse_diff(diff: str) -> tuple[FilePatch, ...]:
    """Parse a unified diff into file patches. Deleting or renaming files is refused."""
    if len(diff) > MAX_DIFF_CHARS:
        msg = f"the diff is longer than {MAX_DIFF_CHARS} characters"
        raise PatchError(msg)
    lines = diff.replace("\r\n", "\n").split("\n")
    patches: list[FilePatch] = []
    i = 0
    while i < len(lines):
        if not lines[i].startswith("--- "):
            i += 1
            continue
        if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            msg = f"line {i + 1}: '---' must be followed by '+++'"
            raise PatchError(msg)
        old_path = _clean_path(lines[i][4:], "a/")
        new_path = _clean_path(lines[i + 1][4:], "b/")
        if new_path is None:
            msg = "the diff deletes a file; a fix may only change or add files"
            raise PatchError(msg)
        if old_path is not None and old_path != new_path:
            msg = f"the diff renames {old_path!r}; a fix may only change or add files"
            raise PatchError(msg)
        i += 2
        hunks: list[_Hunk] = []
        while i < len(lines) and lines[i].startswith("@@"):
            i, hunk = _parse_hunk(lines, i)
            hunks.append(hunk)
        if not hunks:
            msg = f"the diff for {new_path!r} has no hunks"
            raise PatchError(msg)
        patches.append(FilePatch(_check_path(new_path), old_path is None, tuple(hunks)))
    if not patches:
        msg = "no file changes found; expected a unified diff with ---/+++ headers"
        raise PatchError(msg)
    paths = [p.path for p in patches]
    if len(set(paths)) != len(paths):
        msg = "the diff changes the same file twice"
        raise PatchError(msg)
    if len(paths) > MAX_PATCHED_FILES:
        msg = f"the diff changes {len(paths)} files; at most {MAX_PATCHED_FILES} are allowed"
        raise PatchError(msg)
    return tuple(patches)


def _parse_hunk(lines: list[str], i: int) -> tuple[int, _Hunk]:
    match = _HUNK.match(lines[i])
    if match is None:
        msg = f"line {i + 1}: bad hunk header {lines[i]!r}"
        raise PatchError(msg)
    old_start = int(match.group(1))
    old_len = int(match.group(2)) if match.group(2) is not None else 1
    new_len = int(match.group(4)) if match.group(4) is not None else 1
    old: list[str] = []
    new: list[str] = []
    no_newline = False
    i += 1
    while i < len(lines) and (len(old) < old_len or len(new) < new_len):
        line = lines[i]
        if line == _NO_NEWLINE:
            i += 1
            continue
        tag, text = (line[:1], line[1:]) if line else (" ", "")
        if tag == " ":
            old.append(text)
            new.append(text)
        elif tag == "-":
            old.append(text)
        elif tag == "+":
            new.append(text)
        else:
            msg = f"line {i + 1}: unexpected line in hunk: {line!r}"
            raise PatchError(msg)
        i += 1
    if (len(old), len(new)) != (old_len, new_len):
        msg = f"hunk at line {old_start} is shorter than its header says"
        raise PatchError(msg)
    if i < len(lines) and lines[i] == _NO_NEWLINE:
        no_newline = True
        i += 1
    return i, _Hunk(old_start, tuple(old), tuple(new), no_newline)


def _split(text: str) -> tuple[list[str], bool]:
    if text == "":
        return [], True
    ends_with_newline = text.endswith("\n")
    body = text[:-1] if ends_with_newline else text
    return body.split("\n"), ends_with_newline


def _find(lines: list[str], wanted: tuple[str, ...], hint: int, start: int) -> int:
    """Where ``wanted`` starts in ``lines`` at or after ``start``: the hinted line if it
    matches there, else the only other place it matches."""
    size = len(wanted)
    if hint >= start and lines[hint : hint + size] == list(wanted):
        return hint
    found = [
        at for at in range(start, len(lines) - size + 1) if lines[at : at + size] == list(wanted)
    ]
    if len(found) != 1:
        problem = "does not match the file" if not found else "matches more than one place"
        msg = f"hunk at line {hint + 1} {problem}"
        raise PatchError(msg)
    return found[0]


def apply_file_patch(original: str | None, patch: FilePatch) -> str:
    """The file's text after the patch; ``original`` is None for a new file."""
    if patch.new_file and original is not None:
        msg = f"the diff creates {patch.path!r}, which already exists"
        raise PatchError(msg)
    if not patch.new_file and original is None:
        msg = f"the diff changes {patch.path!r}, which does not exist"
        raise PatchError(msg)
    lines, ends_with_newline = _split(original or "")
    out: list[str] = []
    cursor = 0
    for hunk in patch.hunks:
        if hunk.old:
            at = _find(lines, hunk.old, max(hunk.old_start - 1, 0), cursor)
        else:
            at = min(max(hunk.old_start, cursor), len(lines))
        out += lines[cursor:at]
        out += hunk.new
        cursor = at + len(hunk.old)
        if cursor >= len(lines):
            ends_with_newline = not hunk.new_ends_without_newline
    out += lines[cursor:]
    if not out:
        return ""
    return "\n".join(out) + ("\n" if ends_with_newline else "")


def apply_patch(
    files: Mapping[str, str], diff: str, editable: Iterable[str]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Apply ``diff`` to a snapshot of ``files``.

    Returns the new snapshot and the paths it changed. Every changed path must be in
    ``editable`` (a fix touches the service's own code, never tests, CI or secrets).
    """
    allowed = frozenset(editable)
    patched = dict(files)
    changed: list[str] = []
    for patch in parse_diff(diff):
        if patch.path not in allowed:
            msg = f"the diff changes {patch.path!r}, which a fix may not change"
            raise PatchError(msg)
        patched[patch.path] = apply_file_patch(files.get(patch.path), patch)
        changed.append(patch.path)
    if all(patched[p] == files.get(p) for p in changed):
        msg = "the diff changes nothing"
        raise PatchError(msg)
    return patched, tuple(changed)


__all__ = [
    "FIXABLE_CATEGORIES",
    "FIX_ACTION",
    "MAX_DIFF_CHARS",
    "MAX_OUTPUT_CHARS",
    "MAX_PATCHED_FILES",
    "Approval",
    "ChangeRequest",
    "ChangeRequestInput",
    "ChangeRequestKind",
    "Decision",
    "FilePatch",
    "FixDraft",
    "FixProposal",
    "PatchError",
    "SandboxJob",
    "SandboxLimits",
    "SandboxResult",
    "Workspace",
    "apply_file_patch",
    "apply_patch",
    "branch_name",
    "fix_step_id",
    "is_fixable",
    "parse_diff",
    "truncate_output",
]
