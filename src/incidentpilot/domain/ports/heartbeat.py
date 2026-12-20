"""Worker heartbeats (ADR-0049): which workers are alive, for readiness and scaling."""

from typing import Protocol


class Heartbeats(Protocol):
    async def beat(self, worker_id: str, ttl_s: float) -> None:
        """Say this worker is alive for the next ``ttl_s`` seconds."""
        ...

    async def gone(self, worker_id: str) -> None:
        """This worker stopped on purpose."""
        ...

    async def alive(self) -> list[str]:
        """Workers whose last beat has not expired, sorted."""
        ...
