"""GitRepo's failure paths and the diff parser."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from incidentpilot.mcp_servers.repo_runbook import GitError, GitRepo
from incidentpilot.mcp_servers.repo_runbook.code import CodeSearch, check_glob
from incidentpilot.mcp_servers.repo_runbook.diffs import parse_hunks


def test_missing_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def missing(*_: Any, **__: Any) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(GitError, match="git is not installed"):
        GitRepo(tmp_path).run("status")


def test_slow_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def slow(*_: Any, **__: Any) -> None:
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(GitError, match=r"git log took longer than 0\.5 s"):
        GitRepo(tmp_path, timeout_s=0.5).run("log")


def test_failure_without_stderr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def quiet(*args: Any, **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 3, "", "")

    monkeypatch.setattr(subprocess, "run", quiet)
    with pytest.raises(GitError, match="git show failed: exit 3"):
        GitRepo(tmp_path).run("show")


def test_arguments_are_a_list_and_never_a_shell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def record(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", record)
    GitRepo(tmp_path).run("log", "$(rm -rf /)")
    assert seen["command"][-1] == "$(rm -rf /)"
    assert "shell" not in seen
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"


PATCH = """\
diff --git a/demo/a.py b/demo/a.py
deleted file mode 100644
index 1111111..0000000
--- a/demo/a.py
+++ /dev/null
@@ -1,2 +0,0 @@
-x = 1
-y = 2
diff --git a/demo/old.py b/demo/new.py
similarity index 90%
rename from demo/old.py
rename to demo/new.py
index 2222222..3333333 100644
--- a/demo/old.py
+++ b/demo/new.py
@@ -3 +3 @@ def f():
-    return 1
+    return 2
\\ No newline at end of file
"""


def test_parse_deleted_and_renamed_hunks() -> None:
    deleted, renamed = parse_hunks(PATCH)
    assert (deleted.path, deleted.change, deleted.old_start, deleted.old_lines) == (
        "demo/a.py",
        "deleted",
        1,
        2,
    )
    assert deleted.new_lines == 0
    assert deleted.lines == ("-x = 1", "-y = 2")
    assert (renamed.path, renamed.change, renamed.new_start, renamed.new_lines) == (
        "demo/new.py",
        "renamed",
        3,
        1,
    )
    assert renamed.header == "def f():"
    assert renamed.lines[-1] == "\\ No newline at end of file"


def test_parse_nothing() -> None:
    assert parse_hunks("") == []
    assert parse_hunks("diff --git a/x b/x\nBinary files differ\n") == []


def test_symlinks_out_of_the_code_dir_are_not_followed(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("needle\n")
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo/link.txt").symlink_to(tmp_path / "secret.txt")
    (tmp_path / "demo/own.txt").write_text("needle\n")
    found = CodeSearch(tmp_path, "demo", 1000).search("needle", "*", 0)
    assert [m.path for m in found] == ["demo/own.txt"]


def test_check_glob_keeps_good_patterns() -> None:
    assert check_glob("services/*.py") == "services/*.py"
