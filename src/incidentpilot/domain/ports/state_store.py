"""Persistence port for runs and step results (checkpoints)."""

from typing import Protocol
from uuid import UUID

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

    async def get_step_result(self, key: str) -> StepResult | None:
        """Return the result stored under an idempotency key, or None."""
        ...

    async def put_step_result(self, key: str, result: StepResult) -> None:
        """Store a step's result under its idempotency key. Storing twice keeps the first."""
        ...
