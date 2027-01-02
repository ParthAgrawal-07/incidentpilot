"""Run material port: what a person gave for their own investigation, kept only while it runs
(ADR-0072)."""

from typing import Protocol
from uuid import UUID

from incidentpilot.domain.material import Material


class RunMaterialGoneError(RuntimeError):
    """The run was started with material of its own, which has been deleted or has expired."""

    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"the logs and metrics given for run {run_id} are gone")


class RunMaterialStore(Protocol):
    """Material by run. Implementations never store it in the clear."""

    async def put(self, run_id: UUID, material: Material) -> None: ...

    async def get(self, run_id: UUID) -> Material | None:
        """The run's material, or None for a run that reads the server's own systems.

        Raises RunMaterialGoneError when the run had some: it must never read the server's instead.
        """
        ...

    async def forget(self, run_id: UUID) -> None:
        """Delete the material. The run is still known to have had some."""
        ...
