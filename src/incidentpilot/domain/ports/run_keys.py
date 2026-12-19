"""Run keys port: a visitor's own model API key, kept only while their run needs it (ADR-0037)."""

from typing import Protocol
from uuid import UUID

from pydantic import SecretStr


class RunKeyGoneError(RuntimeError):
    """The run was started with its own key, and that key has been deleted or has expired."""

    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"run {run_id} was started with its own key, which is gone")


class RunKeyStore(Protocol):
    """Keys by run. Implementations never store a key in the clear."""

    async def put(self, run_id: UUID, key: SecretStr) -> None: ...

    async def get(self, run_id: UUID) -> SecretStr | None:
        """The run's own key, or None for a run that uses the server's.

        Raises RunKeyGoneError when the run had a key: it must never fall back to the server's.
        """
        ...

    async def forget(self, run_id: UUID) -> None:
        """Delete the key. The run is still known to have had one."""
        ...
