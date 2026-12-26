"""Persistence port for runs and step results (checkpoints)."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable
from uuid import UUID

from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.run import Run, StepResult


class StateStore(Protocol):
    """Saves every version of a run and the result of each finished step.

    In memory for tests and local runs; Postgres from IP-8, so a crashed run can resume.
    """

    async def save_run(self, run: Run) -> None:
        """Insert or replace the run."""
        ...

    async def load_run(self, run_id: UUID) -> Run | None:
        """Return the last saved version, or None when the run was never saved."""
        ...

    async def load_runs(self, run_ids: Sequence[UUID]) -> list[Run]:
        """The runs that exist, in the order asked for, in a fixed number of round trips."""
        ...

    async def get_step_result(self, key: str) -> StepResult | None:
        """Return the result stored under an idempotency key, or None."""
        ...

    async def put_step_result(self, key: str, result: StepResult) -> None:
        """Store a step's result under its idempotency key. Storing twice keeps the first."""
        ...


class StaleClaimError(RuntimeError):
    """A newer owner has taken over a checkpoint."""


@runtime_checkable
class DurableStateStore(StateStore, Protocol):
    """A pending run doubles as its own transactional dispatch record."""

    async def save_for_dispatch(self, run: Run) -> None: ...

    async def dispatch(self, queue: RunQueue, run_id: UUID | None = None) -> None: ...

    def claim_scope(
        self, claim: Claim, queue: RunQueue, ttl: float
    ) -> AbstractAsyncContextManager[None]: ...
