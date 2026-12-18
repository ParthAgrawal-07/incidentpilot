"""Change-request adapters: put an approved fix on a branch, and open a draft PR (IP-16).

Only the API's approve route calls these, after a person approved a fix that passed its tests.
Neither adapter merges anything, ever.

- ``LocalGitChangeRequest`` commits the fix on a new branch of a local checkout, using a
  temporary worktree so the checkout's own working tree is never touched.
- ``GitHubChangeRequest`` does the same, pushes the branch to GitHub and opens a draft pull
  request through the REST API. The token goes to git in an environment variable, never on a
  command line or in a remote URL, so it does not show in process lists or ``.git/config``.

Both are idempotent: approving the same run again returns the same branch and pull request.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx
from pydantic import SecretStr

from incidentpilot.adapters.codebase import RepoCodebase
from incidentpilot.domain.fix import ChangeRequest, ChangeRequestInput, ChangeRequestKind

logger = logging.getLogger(__name__)

AUTHOR_NAME = "IncidentPilot"
AUTHOR_EMAIL = "incidentpilot@users.noreply.github.com"
GITHUB_API = "https://api.github.com"


class ChangeRequestError(RuntimeError):
    """The branch or pull request could not be made."""


def commit_message(request: ChangeRequestInput) -> str:
    proposal = request.proposal
    lines = [
        f"fix({proposal.service}): proposed by IncidentPilot run {request.run_id}",
        "",
        proposal.rationale,
        "",
        f"Approved-by: {request.approver}",
    ]
    if request.comment:
        lines += ["", request.comment]
    return "\n".join(lines) + "\n"


def pull_request_body(request: ChangeRequestInput) -> str:
    proposal = request.proposal
    files = "\n".join(f"- `{path}`" for path in proposal.files)
    body = (
        f"IncidentPilot proposed this fix for `{proposal.service}` in run `{request.run_id}`. "
        "The demo service's tests passed with it in the sandbox, and "
        f"{request.approver} approved it.\n\n"
        f"**Why:** {proposal.rationale}\n\n**Files:**\n{files}\n\n"
        "This is a draft. IncidentPilot never merges; review it like any other change."
    )
    if request.comment:
        body += f"\n\n**Approver's note:** {request.comment}"
    return body


class LocalGitChangeRequest:
    """ChangeRequestPort on a local git checkout: a commit on ``incidentpilot/fix-<run>``."""

    def __init__(self, root: Path, *, base: str = "main") -> None:
        self.root = root
        self.base = base

    async def open(self, request: ChangeRequestInput) -> ChangeRequest:
        commit = await asyncio.to_thread(self.commit, request)
        return ChangeRequest(
            kind=ChangeRequestKind.LOCAL_BRANCH, branch=request.branch, commit=commit
        )

    def commit(self, request: ChangeRequestInput) -> str:
        """Commit the fix on its branch (made from ``base``); return the commit id."""
        branch = request.branch
        existing = self._git(
            "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False
        )
        if existing:
            return existing
        with tempfile.TemporaryDirectory(prefix="incidentpilot-fix-") as tmp:
            tree = Path(tmp) / "tree"
            self._git("worktree", "add", "--detach", str(tree), self.base)
            try:
                self._write(tree, request)
                self._git("add", "--", *request.patched_files, cwd=tree)
                self._git(
                    "-c", f"user.name={AUTHOR_NAME}", "-c", f"user.email={AUTHOR_EMAIL}",
                    "commit", "--no-verify", "--no-gpg-sign", "-m", commit_message(request),
                    cwd=tree,
                )  # fmt: skip
                commit = self._git("rev-parse", "HEAD", cwd=tree)
                self._git("branch", branch, commit)
            finally:
                self._git("worktree", "remove", "--force", str(tree), check=False)
        logger.info("committed the approved fix for run %s on %s", request.run_id, branch)
        return commit

    def _write(self, tree: Path, request: ChangeRequestInput) -> None:
        if request.tested_digest:
            snapshot = RepoCodebase(tree).read_workspace(request.proposal.service)
            if snapshot is None or snapshot.digest(request.proposal.diff) != request.tested_digest:
                msg = "branch base differs from the tested workspace; retest before approval"
                raise ChangeRequestError(msg)
        for path, text in request.patched_files.items():
            target = (tree / path).resolve()
            if not target.is_relative_to(tree.resolve()):
                msg = f"{path!r} is outside the repository"
                raise ChangeRequestError(msg)
            current = target.read_text(encoding="utf-8") if target.is_file() else None
            if current != request.base_files.get(path):
                msg = (
                    f"{path} on {self.base} differs from the code the fix was tested on; "
                    "run the investigation again on the current code"
                )
                raise ChangeRequestError(msg)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def _git(
        self,
        *args: str,
        cwd: Path | None = None,
        check: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> str:
        return run_git(args, cwd or self.root, check=check, env=env)


def run_git(
    args: Sequence[str], cwd: Path, *, check: bool = True, env: Mapping[str, str] | None = None
) -> str:
    """Run git without a shell, hooks or prompts; return its stripped stdout."""
    full_env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "LC_ALL": "C",
        **(env or {}),
    }
    result = subprocess.run(  # noqa: S603 - fixed program, arguments are a list, no shell
        ["git", "-c", "core.hooksPath=/dev/null", *args],  # noqa: S607 - git from PATH
        cwd=cwd,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if check and result.returncode != 0:
        msg = f"git {args[0]} failed: {result.stderr.strip()[-500:]}"
        raise ChangeRequestError(msg)
    return result.stdout.strip() if result.returncode == 0 else ""


class GitHubChangeRequest:
    """ChangeRequestPort on GitHub: the local branch, pushed, plus a draft pull request."""

    def __init__(
        self,
        local: LocalGitChangeRequest,
        http: httpx.AsyncClient,
        token: SecretStr,
        repo: str,
        *,
        base: str = "main",
        push_url: str | None = None,
        api_url: str = GITHUB_API,
    ) -> None:
        owner, _, name = repo.partition("/")
        if not owner or not name or "/" in name:
            msg = f"repo must be 'owner/name', not {repo!r}"
            raise ValueError(msg)
        self.local = local
        self.http = http
        self.token = token
        self.repo = repo
        self.owner = owner
        self.base = base
        self.push_url = push_url or f"https://github.com/{repo}.git"
        self.api_url = api_url.rstrip("/")

    async def open(self, request: ChangeRequestInput) -> ChangeRequest:
        commit = await asyncio.to_thread(self.local.commit, request)
        await asyncio.to_thread(self._push, request.branch)
        url = await self._pull_request(request)
        return ChangeRequest(
            kind=ChangeRequestKind.GITHUB_PR, branch=request.branch, commit=commit, url=url
        )

    def _push(self, branch: str) -> None:
        env: dict[str, str] = {}
        if self.push_url.startswith("https://"):
            host = self.push_url.split("/", 3)[2]
            basic = base64.b64encode(
                f"x-access-token:{self.token.get_secret_value()}".encode()
            ).decode()
            env = {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"http.https://{host}/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
            }
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"
        run_git(["push", "--porcelain", self.push_url, refspec], self.local.root, env=env)

    async def _pull_request(self, request: ChangeRequestInput) -> str:
        headers = {
            "Authorization": f"Bearer {self.token.get_secret_value()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        body = {
            "title": f"fix({request.proposal.service}): IncidentPilot fix for run {request.run_id}",
            "head": request.branch,
            "base": self.base,
            "body": pull_request_body(request),
            "draft": True,
        }
        pulls = f"{self.api_url}/repos/{self.repo}/pulls"
        response = await self.http.post(pulls, json=body, headers=headers)
        if response.status_code == httpx.codes.CREATED:
            return str(response.json()["html_url"])
        if response.status_code == httpx.codes.UNPROCESSABLE_ENTITY:
            found = await self.http.get(
                pulls,
                params={"head": f"{self.owner}:{request.branch}", "state": "all"},
                headers=headers,
            )
            if found.status_code == httpx.codes.OK and found.json():
                return str(found.json()[0]["html_url"])
        msg = f"GitHub refused the pull request: HTTP {response.status_code}"
        raise ChangeRequestError(msg)
