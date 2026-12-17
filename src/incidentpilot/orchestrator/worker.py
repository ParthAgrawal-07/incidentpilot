"""Worker: takes runs off the queue, keeps its lease alive, and executes them (IP-8).

Every state change is checkpointed by the scheduler through the StateStore, so if this process
dies, its lease expires, ``recover`` puts the run back on the queue, and the next worker
resumes it: steps with a stored result are not run again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable

from incidentpilot.domain.memory import past_incident
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.state_store import StateStore
from incidentpilot.domain.run import Run
from incidentpilot.orchestrator.scheduler import DagScheduler

logger = logging.getLogger("incidentpilot.worker")


class LeaseLostError(RuntimeError):
    """The worker could not renew its claim, so it stopped working on the run."""

    def __init__(self, claim: Claim) -> None:
        super().__init__(f"lost the lease on run {claim.run_id}")
        self.claim = claim


class Worker:
    """Runs one claimed run at a time. Start as many workers (processes) as needed."""

    def __init__(
        self,
        queue: RunQueue,
        store: StateStore,
        scheduler: DagScheduler,
        *,
        lease_ttl_s: float = 30.0,
        renew_every_s: float | None = None,
        wait_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        memory: IncidentMemory | None = None,
    ) -> None:
        renew = lease_ttl_s / 3 if renew_every_s is None else renew_every_s
        if lease_ttl_s <= 0:
            msg = "the lease must last longer than 0 s"
            raise ValueError(msg)
        if not 0 < renew < lease_ttl_s:
            msg = "renew the lease more often than it expires"
            raise ValueError(msg)
        if wait_s < 0:
            msg = "waiting time cannot be negative"
            raise ValueError(msg)
        self.queue = queue
        self.store = store
        self.scheduler = scheduler
        self.lease_ttl_s = lease_ttl_s
        self.renew_every_s = renew
        self.wait_s = wait_s
        self.sleep = sleep
        self.monotonic = monotonic
        self.memory = memory

    async def submit(self, run: Run) -> None:
        """Checkpoint a new run, then queue it. Saving first means a queued id always loads."""
        await self.store.save_run(run)
        await self.queue.enqueue(run.id)

    async def run_once(self) -> Run | None:
        """Claim one run and execute it. Returns the run as it ended, or None if none ran."""
        claim = await self.queue.claim(self.lease_ttl_s, self.wait_s)
        if claim is None:
            return None
        run = await self.store.load_run(claim.run_id)
        if run is None:
            logger.warning("run %s was queued but never saved; dropping it", claim.run_id)
            await self.queue.complete(claim)
            return None
        try:
            finished = await self._execute(run, claim)
        except LeaseLostError:
            logger.warning("lost the lease on run %s; another worker will resume it", run.id)
            return None
        except asyncio.CancelledError:
            await self.queue.release(claim)
            raise
        except Exception:
            # A bug, not a step failure (the scheduler records those). Take the run off the
            # queue so it cannot loop forever; its last checkpoint shows where it stopped.
            await self.queue.complete(claim)
            raise
        if not await self.queue.complete(claim):
            logger.warning("run %s finished after its lease expired", run.id)
        await self._remember(finished)
        return finished

    async def _remember(self, run: Run) -> None:
        """Add a resolved run to the incident memory (IP-18). A failure is logged, never
        raised: the run is already finished and saved."""
        incident = past_incident(run) if self.memory is not None else None
        if incident is None or self.memory is None:
            return
        try:
            await self.memory.remember(incident)
        except Exception:
            logger.warning("could not remember run %s in incident memory", run.id, exc_info=True)

    async def run_forever(self, stop: asyncio.Event) -> int:
        """Work until ``stop`` is set; return how many runs this worker finished.

        Expired leases are recovered at start and then once per lease period.
        """
        finished = 0
        next_recovery = self.monotonic()
        while not stop.is_set():
            if self.monotonic() >= next_recovery:
                recovered = await self.queue.recover()
                if recovered:
                    logger.info("put %d abandoned run(s) back on the queue", len(recovered))
                next_recovery = self.monotonic() + self.lease_ttl_s
            try:
                if await self.run_once() is not None:
                    finished += 1
            except Exception:
                logger.exception("worker error; carrying on with the next run")
        return finished

    async def _execute(self, run: Run, claim: Claim) -> Run:
        execution = asyncio.create_task(self.scheduler.execute(run))
        keeper = asyncio.create_task(self._keep_lease(claim, execution))
        try:
            return await execution
        except asyncio.CancelledError:
            if keeper.done() and not keeper.cancelled() and keeper.result():
                raise LeaseLostError(claim) from None
            raise
        finally:
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper

    async def _keep_lease(self, claim: Claim, execution: asyncio.Task[Run]) -> bool:
        """Renew until cancelled. If the lease is gone, stop the execution and return True."""
        while True:
            await self.sleep(self.renew_every_s)
            try:
                renewed = await self.queue.renew(claim, self.lease_ttl_s)
            except Exception:
                # Renewals run several times per lease, so one failed call is not fatal.
                logger.warning("could not renew the lease on run %s", claim.run_id, exc_info=True)
                continue
            if not renewed:
                execution.cancel()
                return True
