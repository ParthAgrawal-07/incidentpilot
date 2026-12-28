"""Work queue port: hands runs to workers, one worker per run at a time."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Claim:
    """A worker's exclusive lease on one run. ``token`` proves who holds it."""

    run_id: UUID
    token: str
    lost: int = 0
    """How many workers before this one went away while they held the run (ADR-0065)."""


class RunQueue(Protocol):
    """A reliable queue of run ids with a lease per run.

    A claimed run stays on the queue until the worker completes it. The lease expires unless
    renewed, so when a worker dies its run goes back to the queue (``recover``) and another
    worker resumes it from the last checkpoint. Delivery is at least once.
    """

    async def enqueue(self, run_id: UUID) -> None:
        """Add a run to the back of the queue."""
        ...

    async def claim(self, ttl_s: float, wait_s: float) -> Claim | None:
        """Take the next run and lease it for ``ttl_s`` seconds.

        Waits up to ``wait_s`` seconds for work. Returns None when nothing could be claimed.
        """
        ...

    async def renew(self, claim: Claim, ttl_s: float) -> bool:
        """Extend the lease. False means it was lost and the run may be running elsewhere."""
        ...

    async def complete(self, claim: Claim) -> bool:
        """Remove the run from the queue and end the lease. False when the lease was lost."""
        ...

    async def release(self, claim: Claim) -> bool:
        """Give the run back to the front of the queue (e.g. on shutdown) and end the lease."""
        ...

    async def recover(self) -> list[UUID]:
        """Put back every claimed run whose lease has expired, counting that as lost once more
        (``Claim.lost``); return their ids."""
        ...

    async def waiting(self) -> int:
        """How many runs nobody has claimed yet."""
        ...
