"""Unit: the fix agent's patch model (IP-16). Parsing and applying unified diffs is pure."""

from __future__ import annotations

import difflib
from uuid import UUID

import pytest

from incidentpilot.domain.findings import RootCauseCategory
from incidentpilot.domain.fix import (
    MAX_DIFF_CHARS,
    MAX_PATCHED_FILES,
    ChangeRequestInput,
    FixProposal,
    PatchError,
    apply_file_patch,
    apply_patch,
    branch_name,
    is_fixable,
    parse_diff,
    truncate_output,
)

SERVICE = "demo/services/payments.py"
ORIGINAL = """\
import time


def charge(amount: int) -> int:
    if amount < 0:
        raise ValueError("negative")
    time.sleep(5)
    return amount


def refund(amount: int) -> int:
    return -amount
"""
FIXED = ORIGINAL.replace("    time.sleep(5)\n", "")


def diff_of(before: str, after: str, path: str = SERVICE) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def test_a_generated_diff_round_trips() -> None:
    patched, changed = apply_patch({SERVICE: ORIGINAL}, diff_of(ORIGINAL, FIXED), [SERVICE])
    assert patched[SERVICE] == FIXED
    assert changed == (SERVICE,)


def test_other_files_in_the_snapshot_are_left_alone() -> None:
    files = {SERVICE: ORIGINAL, "tests/demo/test_services.py": "assert True\n"}
    patched, _ = apply_patch(files, diff_of(ORIGINAL, FIXED), [SERVICE])
    assert patched["tests/demo/test_services.py"] == "assert True\n"
    assert files[SERVICE] == ORIGINAL  # the input is not changed


def test_several_hunks_in_one_file_apply_in_order() -> None:
    after = ORIGINAL.replace("import time\n", "import time  # noqa\n").replace(
        "return -amount", "return 0 - amount"
    )
    diff = "".join(
        difflib.unified_diff(
            ORIGINAL.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{SERVICE}",
            tofile=f"b/{SERVICE}",
            n=1,
        )
    )
    assert diff.count("@@ -") == 2
    patched, _ = apply_patch({SERVICE: ORIGINAL}, diff, [SERVICE])
    assert patched[SERVICE] == after


def test_a_hunk_with_wrong_line_numbers_still_applies_where_it_matches_once() -> None:
    diff = diff_of(ORIGINAL, FIXED).replace("@@ -2,", "@@ -40,").replace("@@ -1,", "@@ -40,")
    patched, _ = apply_patch({SERVICE: ORIGINAL}, diff, [SERVICE])
    assert patched[SERVICE] == FIXED


def test_a_hunk_that_matches_nothing_is_refused() -> None:
    diff = diff_of(ORIGINAL.replace("time.sleep(5)", "time.sleep(9)"), FIXED)
    with pytest.raises(PatchError, match="does not match the file"):
        apply_patch({SERVICE: ORIGINAL}, diff, [SERVICE])


def test_a_hunk_that_matches_two_places_far_from_its_hint_is_refused() -> None:
    text = "x = 1\ny = 2\n" * 2
    diff = f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -9,1 +9,1 @@\n-x = 1\n+x = 3\n"
    with pytest.raises(PatchError, match="more than one place"):
        apply_patch({SERVICE: text}, diff, [SERVICE])


def test_the_hinted_place_wins_when_a_hunk_matches_twice() -> None:
    text = "x = 1\ny = 2\n" * 2
    diff = f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -3,1 +3,1 @@\n-x = 1\n+x = 3\n"
    patched, _ = apply_patch({SERVICE: text}, diff, [SERVICE])
    assert patched[SERVICE] == "x = 1\ny = 2\nx = 3\ny = 2\n"


def test_only_editable_files_may_change() -> None:
    test_file = "tests/demo/test_services.py"
    diff = diff_of("assert True\n", "assert 1\n", test_file)
    with pytest.raises(PatchError, match="may not change"):
        apply_patch({test_file: "assert True\n"}, diff, [SERVICE])


def test_a_diff_that_changes_nothing_is_refused() -> None:
    diff = f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -1,1 +1,1 @@\n-import time\n+import time\n"
    with pytest.raises(PatchError, match="changes nothing"):
        apply_patch({SERVICE: ORIGINAL}, diff, [SERVICE])


def test_a_new_file_can_be_added_when_editable() -> None:
    path = "demo/common/limits.py"
    diff = diff_of("", "LIMIT = 3\n", path).replace(f"--- a/{path}", "--- /dev/null")
    patched, changed = apply_patch({}, diff, [path])
    assert patched[path] == "LIMIT = 3\n"
    assert changed == (path,)


def test_adding_a_file_that_exists_is_refused() -> None:
    diff = f"--- /dev/null\n+++ b/{SERVICE}\n@@ -0,0 +1,1 @@\n+x = 1\n"
    with pytest.raises(PatchError, match="already exists"):
        apply_patch({SERVICE: ORIGINAL}, diff, [SERVICE])


def test_changing_a_missing_file_is_refused() -> None:
    with pytest.raises(PatchError, match="does not exist"):
        apply_patch({}, diff_of(ORIGINAL, FIXED), [SERVICE])


@pytest.mark.parametrize(
    ("diff", "problem"),
    [
        ("just some prose", "no file changes found"),
        (f"--- a/{SERVICE}\nnot a header\n", "must be followed by"),
        (f"--- a/{SERVICE}\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n", "deletes a file"),
        (f"--- a/old.py\n+++ b/{SERVICE}\n@@ -1 +1 @@\n-x\n+y\n", "renames"),
        (f"--- a/{SERVICE}\n+++ b/{SERVICE}\n", "has no hunks"),
        (f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ bad @@\n", "bad hunk header"),
        (f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -1,2 +1,2 @@\n-x\n", "shorter than"),
        (f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -1 +1 @@\n?x\n+y\n", "unexpected line"),
        ("--- a/../etc/passwd\n+++ b/../etc/passwd\n@@ -1 +1 @@\n-x\n+y\n", "relative path"),
        ("--- /etc/passwd\n+++ /etc/passwd\n@@ -1 +1 @@\n-x\n+y\n", "relative path"),
        ("--- a/x\\y.py\n+++ b/x\\y.py\n@@ -1 +1 @@\n-x\n+y\n", "relative path"),
    ],
)
def test_malformed_or_unsafe_diffs_are_refused(diff: str, problem: str) -> None:
    with pytest.raises(PatchError, match=problem):
        parse_diff(diff)


def test_the_same_file_twice_is_refused() -> None:
    one = diff_of(ORIGINAL, FIXED)
    with pytest.raises(PatchError, match="same file twice"):
        parse_diff(one + one)


def test_too_many_files_are_refused() -> None:
    diff = "".join(diff_of("a\n", "b\n", f"demo/f{n}.py") for n in range(MAX_PATCHED_FILES + 1))
    with pytest.raises(PatchError, match="at most"):
        parse_diff(diff)


def test_a_huge_diff_is_refused_before_parsing() -> None:
    with pytest.raises(PatchError, match="longer than"):
        parse_diff("x" * (MAX_DIFF_CHARS + 1))


def test_git_style_headers_and_preamble_are_understood() -> None:
    diff = f"diff --git a/{SERVICE} b/{SERVICE}\nindex 1234..5678 100644\n" + diff_of(
        ORIGINAL, FIXED
    ).replace(f"a/{SERVICE}", f"a/{SERVICE}\t2026-12-16")
    (patch,) = parse_diff(diff)
    assert patch.path == SERVICE
    assert not patch.new_file


def test_windows_line_endings_in_the_diff_are_accepted() -> None:
    diff = diff_of(ORIGINAL, FIXED).replace("\n", "\r\n")
    patched, _ = apply_patch({SERVICE: ORIGINAL}, diff, [SERVICE])
    assert patched[SERVICE] == FIXED


def test_a_missing_final_newline_is_kept_or_added_as_the_diff_says() -> None:
    head = f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -1,2 +1,2 @@\n a\n"
    adds = head + "-b\n\\ No newline at end of file\n+c\n"
    patched, _ = apply_patch({SERVICE: "a\nb"}, adds, [SERVICE])
    assert patched[SERVICE] == "a\nc\n"
    drops = head + "-c\n+d\n\\ No newline at end of file\n"
    patched, _ = apply_patch({SERVICE: "a\nc\n"}, drops, [SERVICE])
    assert patched[SERVICE] == "a\nd"


def test_a_pure_insertion_hunk_lands_after_its_line() -> None:
    diff = f"--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -1,0 +2,1 @@\n+inserted\n"
    (patch,) = parse_diff(diff)
    assert apply_file_patch("first\nsecond\n", patch) == "first\ninserted\nsecond\n"


def test_emptying_a_file_gives_an_empty_text() -> None:
    (patch,) = parse_diff(diff_of("only\n", ""))
    assert apply_file_patch("only\n", patch) == ""


@pytest.mark.parametrize(
    ("category", "fixable"),
    [(RootCauseCategory.CODE_CHANGE, True), (None, False)]
    + [(c, False) for c in RootCauseCategory if c is not RootCauseCategory.CODE_CHANGE],
)
def test_only_code_caused_incidents_get_a_fix(
    category: RootCauseCategory | None, fixable: bool
) -> None:
    assert is_fixable(category) is fixable


def test_long_output_keeps_its_end() -> None:
    text = "start " + "x" * 50 + " 3 passed"
    cut = truncate_output(text, limit=20)
    assert cut.endswith(" 3 passed")
    assert "characters cut" in cut
    assert truncate_output("short", limit=20) == "short"


def test_the_fix_branch_is_the_same_for_the_same_run() -> None:
    run_id = UUID("12345678-1234-5678-1234-567812345678")
    assert branch_name(run_id) == "incidentpilot/fix-123456781234"
    proposal = FixProposal(service="payments", diff="x", rationale="y", files=(SERVICE,))
    request = ChangeRequestInput(run_id, proposal, "parth", None, {}, {})
    assert request.branch == branch_name(run_id)
