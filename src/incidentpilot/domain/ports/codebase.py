"""Codebase port: the code a fix may change, and how to test it."""

from typing import Protocol

from incidentpilot.domain.fix import Workspace


class CodebasePort(Protocol):
    """Reads a snapshot of one service's code from the repository the incident is about."""

    async def workspace(self, service: str) -> Workspace | None:
        """The service's files, the paths a fix may edit and its test command, or None when
        the repository has no code for that service."""
        ...
