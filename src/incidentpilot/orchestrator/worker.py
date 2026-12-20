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
from incidentpilot.domain.notify import notice_of
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.notifier import Notifier
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.state_store import DurableStateStore, StaleClaimError, StateStore
from incidentpilot.domain.run import Run, RunStatus
from incidentpilot.orchestrator.context import UnknownActionError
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
        notifier: Notifier | None = None,
        public_url: str | None = None,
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
        self.notifier = notifier
        self.public_url = public_url

    async def submit(self, run: Run) -> None:
        """Checkpoint a new run, then queue it. Saving first means a queued id always loads."""
        if isinstance(self.store, DurableStateStore):
            await self.store.save_for_dispatch(run)
            await self.store.dispatch(self.queue, run.id)
        else:
            await self.store.save_run(run)
            await self.queue.enqueue(run.id)

    async def run_once(self) -> Run | None:
        """Claim one run and execute it. Returns the run as it ended, or None if none ran."""
        claim = await self.queue.claim(self.lease_ttl_s, self.wait_s)
        if claim is None:
            return None
        if isinstance(self.store, DurableStateStore):
            try:
                async with self.store.claim_scope(claim, self.queue, self.lease_ttl_s):
                    return await self._claimed(claim)
            except StaleClaimError:
                logger.warning("stale checkpoint owner for %s", claim.run_id)
                return None
        return await self._claimed(claim)

    async def _claimed(self, claim: Claim) -> Run | None:
        run = await self.store.load_run(claim.run_id)
        if run is None:
            logger.warning("run %s was queued but never saved; dropping it", claim.run_id)
            await self.queue.complete(claim)
            return None
        try:
            finished = await self._execute(run, claim)
        except (LeaseLostError, StaleClaimError):
            logger.warning("lost the lease on run %s; another worker will resume it", run.id)
            return None
        except asyncio.CancelledError:
            await self.queue.release(claim)
            raise
        except Exception as exc:
            # If even recovery cannot reach the store, leave the claim to expire.
            latest = await self.store.load_run(run.id)
            if latest is None or latest.is_terminal or latest.status is RunStatus.WAITING_APPROVAL:
                await self.queue.complete(claim)
                raise
            if not await self.queue.renew(claim, self.lease_ttl_s):
                return None
            failures = latest.recovery_failures + 1
            latest = latest.model_copy(update={"recovery_failures": failures})
            if failures >= 3 or isinstance(exc, UnknownActionError):
                if latest.status is RunStatus.PENDING:
                    latest = latest.move_to(RunStatus.RUNNING)
                failed = latest.move_to(RunStatus.FAILED, f"worker failure: {type(exc).__name__}")
                await self.store.save_run(failed)
                await self.queue.complete(claim)
                await self._notify(failed)
            else:
                await self.store.save_run(latest)
                await self.queue.release(claim)
            raise
        if not await self.queue.complete(claim):
            logger.warning("run %s finished after its lease expired", run.id)
        await self._remember(finished)
        await self._notify(finished)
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

    async def _notify(self, run: Run) -> None:
        """Tell the team the run stopped (ADR-0047). Logged, never raised, like ``_remember``."""
        notice = notice_of(run, self.public_url) if self.notifier is not None else None
        if notice is None or self.notifier is None:
            return
        try:
            await self.notifier.notify(notice)
        except Exception:
            logger.warning("could not send the notice for run %s", run.id, exc_info=True)

    async def run_forever(self, stop: asyncio.Event) -> int:
        """Work until ``stop`` is set; return how many runs this worker finished.

        Expired leases are recovered at start and then once per lease period.
        """
        finished = 0
        next_recovery = self.monotonic()
        while not stop.is_set():
            try:
                if self.monotonic() >= next_recovery:
                    if isinstance(self.store, DurableStateStore):
                        await self.store.dispatch(self.queue)
                    recovered = await self.queue.recover()
                    if recovered:
                        logger.info("put %d abandoned run(s) back on the queue", len(recovered))
                    next_recovery = self.monotonic() + self.lease_ttl_s
                if await self.run_once() is not None:
                    finished += 1
            except Exception:
                logger.exception("worker error; carrying on with the next run")
                await self.sleep(min(1.0, self.renew_every_s))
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
        deadline = self.monotonic() + self.lease_ttl_s
        while True:
            await self.sleep(min(self.renew_every_s, max(0.0, deadline - self.monotonic())))
            started = self.monotonic()
            if started >= deadline:
                execution.cancel()
                return True
            try:
                async with asyncio.timeout(deadline - started):
                    renewed = await self.queue.renew(claim, self.lease_ttl_s)
                deadline = started + self.lease_ttl_s
            except Exception:
                # Renewals run several times per lease, so one failed call is not fatal.
                logger.warning("could not renew the lease on run %s", claim.run_id, exc_info=True)
                continue
            if not renewed:
                execution.cancel()
                return True
