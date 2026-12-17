"""Fakes for the fix and approval ports (IP-16): a codebase, a sandbox, a change-request sink."""

from __future__ import annotations

import difflib
from collections.abc import Callable

from incidentpilot.domain.fix import (
    ChangeRequest,
    ChangeRequestInput,
    ChangeRequestKind,
    SandboxJob,
    SandboxResult,
    Workspace,
)

SERVICE_FILE = "demo/services/payments.py"
TEST_FILE = "tests/demo/test_services.py"
BROKEN = """\
import time


def charge(amount: int) -> int:
    time.sleep(5)
    return amount
"""
FIXED = BROKEN.replace("    time.sleep(5)\n", "")


def diff_of(before: str, after: str, path: str = SERVICE_FILE) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


GOOD_DIFF = diff_of(BROKEN, FIXED)


def workspace(service: str = "payments", code: str = BROKEN) -> Workspace:
    return Workspace(
        service=service,
        files={SERVICE_FILE: code, TEST_FILE: "def test_ok():\n    assert True\n"},
        editable=(SERVICE_FILE,),
        shown=(SERVICE_FILE,),
        test_command=("python", "-m", "pytest", "-q"),
    )


class FakeCodebase:
    def __init__(self, found: Workspace | None = None) -> None:
        self.found = found if found is not None else workspace()
        self.asked: list[str] = []

    async def workspace(self, service: str) -> Workspace | None:
        self.asked.append(service)
        return self.found if self.found.service == service else None


class FakeSandbox:
    """Answers every job with ``result``, or with ``judge(job)`` when given."""

    def __init__(
        self,
        result: SandboxResult | None = None,
        judge: Callable[[SandboxJob], SandboxResult] | None = None,
    ) -> None:
        self.result = result or SandboxResult(passed=True, exit_code=0, output="1 passed")
        self.judge = judge
        self.jobs: list[SandboxJob] = []

    async def run(self, job: SandboxJob) -> SandboxResult:
        self.jobs.append(job)
        return self.judge(job) if self.judge is not None else self.result


class FakeChangeRequests:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.opened: list[ChangeRequestInput] = []

    async def open(self, request: ChangeRequestInput) -> ChangeRequest:
        self.opened.append(request)
        if self.error is not None:
            raise self.error
        return ChangeRequest(
            kind=ChangeRequestKind.GITHUB_PR,
            branch=request.branch,
            commit="abc123",
            url="https://github.com/example/demo/pull/7",
        )
