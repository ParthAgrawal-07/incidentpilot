"""Change-request adapters on a real (temporary) git repository and a fake GitHub API (IP-16)."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.change_request import (
    AUTHOR_EMAIL,
    ChangeRequestError,
    GitHubChangeRequest,
    LocalGitChangeRequest,
    commit_message,
    pull_request_body,
    run_git,
)
from incidentpilot.domain.fix import ChangeRequestInput, ChangeRequestKind, FixProposal
from tests.support.fixes import BROKEN, FIXED, GOOD_DIFF, SERVICE_FILE

RUN_ID = UUID("12345678-1234-5678-1234-567812345678")
TOKEN = SecretStr("ghp_test_token_never_in_argv")


def request(*, base: str = BROKEN, comment: str | None = "ship it") -> ChangeRequestInput:
    proposal = FixProposal(
        service="payments", diff=GOOD_DIFF, rationale="Drop the sleep.", files=(SERVICE_FILE,)
    )
    return ChangeRequestInput(
        run_id=RUN_ID,
        proposal=proposal,
        approver="parth",
        comment=comment,
        base_files={SERVICE_FILE: base},
        patched_files={SERVICE_FILE: FIXED},
    )


def git(repo: Path, *args: str) -> str:
    return run_git(args, repo)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "demo/services").mkdir(parents=True)
    (root / SERVICE_FILE).write_text(BROKEN)
    (root / "README.md").write_text("demo\n")
    git(root, "add", ".")
    git(
        root, "-c", "user.name=t", "-c", "user.email=t@example.com",
        "commit", "-q", "--no-gpg-sign", "-m", "init",
    )  # fmt: skip
    return root


def test_messages_say_who_approved_and_that_nothing_merges() -> None:
    message = commit_message(request())
    assert message.startswith("fix(payments): proposed by IncidentPilot run 12345678")
    assert "Approved-by: parth" in message
    assert "ship it" in message
    body = pull_request_body(request(comment=None))
    assert "never merges" in body
    assert f"`{SERVICE_FILE}`" in body
    assert "Approver's note" not in body


def test_the_branch_name_comes_from_the_run() -> None:
    assert request().branch == "incidentpilot/fix-123456781234"


async def test_a_local_change_request_commits_on_a_new_branch_and_leaves_the_checkout(
    repo: Path,
) -> None:
    head = git(repo, "rev-parse", "HEAD")
    made = await LocalGitChangeRequest(repo).open(request())
    assert made.kind is ChangeRequestKind.LOCAL_BRANCH
    assert made.url is None
    assert git(repo, "rev-parse", made.branch) == made.commit
    assert git(repo, "show", f"{made.branch}:{SERVICE_FILE}") + "\n" == FIXED
    assert git(repo, "log", "-1", "--format=%ae", made.branch) == AUTHOR_EMAIL
    assert git(repo, "rev-parse", f"{made.branch}~1") == head
    assert git(repo, "rev-parse", "HEAD") == head
    assert (repo / SERVICE_FILE).read_text() == BROKEN
    assert git(repo, "status", "--porcelain") == ""
    assert "incidentpilot-fix-" not in git(repo, "worktree", "list")


async def test_approving_again_returns_the_same_commit(repo: Path) -> None:
    local = LocalGitChangeRequest(repo)
    first = await local.open(request())
    second = await local.open(request())
    assert first == second


async def test_code_that_moved_on_main_is_refused(repo: Path) -> None:
    with pytest.raises(ChangeRequestError, match="differs from the code the fix was tested on"):
        await LocalGitChangeRequest(repo).open(request(base="something else\n"))
    assert git(repo, "branch", "--list", "incidentpilot/*") == ""
    assert "incidentpilot-fix-" not in git(repo, "worktree", "list")


async def test_a_path_out_of_the_repository_is_refused(repo: Path) -> None:
    bad = request().__class__(
        run_id=RUN_ID,
        proposal=request().proposal,
        approver="parth",
        comment=None,
        base_files={"../escape.py": BROKEN},
        patched_files={"../escape.py": FIXED},
    )
    with pytest.raises(ChangeRequestError, match="outside the repository"):
        await LocalGitChangeRequest(repo).open(bad)


async def test_a_missing_base_branch_is_an_error(repo: Path) -> None:
    with pytest.raises(ChangeRequestError, match="git worktree failed"):
        await LocalGitChangeRequest(repo, base="nope").open(request())


# ---- GitHub --------------------------------------------------------------------------------------


class FakeGitHub:
    def __init__(self, create_status: int = 201, existing: list[dict[str, str]] | None = None):
        self.create_status = create_status
        self.existing = existing or []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "POST":
            return httpx.Response(
                self.create_status, json={"html_url": "https://github.com/o/demo/pull/9"}
            )
        return httpx.Response(200, json=self.existing)


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    run_git(["init", "-q", "--bare", str(bare)], tmp_path)
    return bare


def github(repo: Path, remote: Path, api: FakeGitHub) -> GitHubChangeRequest:
    http = httpx.AsyncClient(transport=httpx.MockTransport(api))
    return GitHubChangeRequest(
        LocalGitChangeRequest(repo), http, TOKEN, "o/demo", push_url=str(remote)
    )


async def test_github_pushes_the_branch_and_opens_a_draft(repo: Path, remote: Path) -> None:
    api = FakeGitHub()
    made = await github(repo, remote, api).open(request())
    assert made.kind is ChangeRequestKind.GITHUB_PR
    assert made.url == "https://github.com/o/demo/pull/9"
    assert run_git(["rev-parse", made.branch], remote) == made.commit
    (sent,) = api.requests
    assert sent.url == "https://api.github.com/repos/o/demo/pulls"
    assert sent.headers["Authorization"] == f"Bearer {TOKEN.get_secret_value()}"
    body = json.loads(sent.content)
    assert body["draft"] is True
    assert body["head"] == made.branch
    assert body["base"] == "main"


async def test_an_existing_pull_request_is_returned_again(repo: Path, remote: Path) -> None:
    api = FakeGitHub(422, existing=[{"html_url": "https://github.com/o/demo/pull/3"}])
    made = await github(repo, remote, api).open(request())
    assert made.url == "https://github.com/o/demo/pull/3"
    assert api.requests[1].url.params["head"] == f"o:{made.branch}"


@pytest.mark.parametrize(("status", "existing"), [(403, None), (422, [])])
async def test_github_refusing_is_an_error(
    repo: Path, remote: Path, status: int, existing: list[dict[str, str]] | None
) -> None:
    with pytest.raises(ChangeRequestError, match=f"HTTP {status}"):
        await github(repo, remote, FakeGitHub(status, existing)).open(request())


async def test_a_failed_push_is_an_error(repo: Path, tmp_path: Path) -> None:
    api = FakeGitHub()
    with pytest.raises(ChangeRequestError, match="git push failed"):
        await github(repo, tmp_path / "no-such-remote.git", api).open(request())
    assert api.requests == []


def test_the_token_goes_to_git_in_the_environment_not_the_command_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run_git(args: list[str], cwd: Path, **kwargs: object) -> str:
        seen["args"] = args
        seen["env"] = kwargs.get("env")
        return ""

    monkeypatch.setattr("incidentpilot.adapters.change_request.run_git", fake_run_git)
    http = httpx.AsyncClient(transport=httpx.MockTransport(FakeGitHub()))
    adapter = GitHubChangeRequest(LocalGitChangeRequest(repo), http, TOKEN, "o/demo")
    adapter._push("incidentpilot/fix-1")
    assert TOKEN.get_secret_value() not in " ".join(seen["args"])  # type: ignore[arg-type]
    env = seen["env"]
    assert isinstance(env, dict)
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")


@pytest.mark.parametrize("repo_name", ["demo", "o/", "/demo", "o/demo/x"])
def test_the_repository_must_be_owner_slash_name(repo: Path, repo_name: str) -> None:
    http = httpx.AsyncClient()
    with pytest.raises(ValueError, match="owner/name"):
        GitHubChangeRequest(LocalGitChangeRequest(repo), http, TOKEN, repo_name)


async def test_reject_unrelated_workspace_drift_on_target_branch(repo: Path) -> None:
    from dataclasses import replace

    from incidentpilot.adapters.codebase import RepoCodebase

    workspace = await RepoCodebase(repo).workspace("payments")
    assert workspace
    approved = replace(request(), tested_digest=workspace.digest(GOOD_DIFF))
    (repo / "demo/services/other.py").write_text("# later change")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-m", "update")
    with pytest.raises(ChangeRequestError, match="retest"):
        await LocalGitChangeRequest(repo).open(approved)
