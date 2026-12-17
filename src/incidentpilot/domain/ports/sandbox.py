"""Sandbox port: run a fix's tests in a throwaway, locked-down environment."""

from typing import Protocol

from incidentpilot.domain.fix import SandboxJob, SandboxResult


class SandboxPort(Protocol):
    """Runs ``job.command`` over ``job.files`` somewhere that cannot harm the host.

    Each call gets a fresh environment with no network, a read-only root, CPU, memory and
    process limits, and a hard timeout (``job.limits``); nothing survives the call. A test
    failure, a timeout or running out of memory is a result (``passed`` False), not an error.
    Raise only when the sandbox itself cannot be used (e.g. Docker is not running).
    """

    async def run(self, job: SandboxJob) -> SandboxResult: ...
