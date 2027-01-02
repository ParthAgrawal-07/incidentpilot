"""Worker: takes runs off the queue, keeps its lease alive, and executes them (IP-8).

Every state change is checkpointed by the scheduler through the StateStore, so if this process
dies, its lease expires, ``recover`` puts the run back on the queue, and the next worker
resumes it: steps with a stored result are not run again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable
from uuid import UUID

from incidentpilot.domain.memory import is_urgent, past_incident
from incidentpilot.domain.notify import notice_of
from incidentpilot.domain.ports.heartbeat import Heartbeats
from incidentpilot.domain.ports.incident_memory import IncidentMemory
from incidentpilot.domain.ports.notifier import Notifier
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.state_store import DurableStateStore, StaleClaimError, StateStore
from incidentpilot.domain.run import Run, RunStatus
from incidentpilot.orchestrator.context import UnknownActionError
from incidentpilot.orchestrator.scheduler import DagScheduler
from incidentpilot.orchestrator.tracing import working_on

logger = logging.getLogger("incidentpilot.worker")

MOST_FAILURES = 3
"""A run that breaks its worker this often is given up, so it cannot do so for ever (ADR-0065)."""

UPKEEP_EVERY_S = 24 * 3600.0


def default_worker_id() -> str:
    """The host name (the container id under Docker) and the process id."""
    return f"{socket.gethostname()}-{os.getpid()}"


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
        heartbeats: Heartbeats | None = None,
        worker_id: str | None = None,
        upkeep: Callable[[], Awaitable[object]] | None = None,
        forget: Callable[[UUID], Awaitable[object]] | None = None,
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
        self.heartbeats = heartbeats
        self.worker_id = worker_id or default_worker_id()
        self.upkeep = upkeep
        """Clears away what is no longer needed, at start and then once a day (ADR-0069)."""
        self.forget = forget
        """Deletes what was kept for one run only, its key and its material, once it has ended."""

    async def submit(self, run: Run) -> None:
        """Checkpoint a new run, then queue it. Saving first means a queued id always loads."""
        if isinstance(self.store, DurableStateStore):
            await self.store.save_for_dispatch(run)
            await self.store.dispatch(self.queue, run.id)
        else:
            await self.store.save_run(run)
            await self.queue.enqueue(run.id, urgent=is_urgent(run))

    async def run_once(self) -> Run | None:
        """Claim one run and execute it. Returns the run as it ended, or None if none ran."""
        claim = await self.queue.claim(self.lease_ttl_s, self.wait_s)
        if claim is None:
            return None
        with working_on(claim.run_id):
            return await self._claim_and_work(claim)

    async def _claim_and_work(self, claim: Claim) -> Run | None:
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
        if claim.lost >= MOST_FAILURES and run.status in (RunStatus.PENDING, RunStatus.RUNNING):
            reason = f"{claim.lost} workers stopped while running it"
            logger.error("giving up run %s: too many workers stopped while running it", run.id)
            return await self._give_up(run, claim, reason)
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
            if failures >= MOST_FAILURES or isinstance(exc, UnknownActionError):
                await self._give_up(latest, claim, f"worker failure: {type(exc).__name__}")
            else:
                await self.store.save_run(latest)
                await self.queue.release(claim)
            raise
        if not await self.queue.complete(claim):
            logger.warning("run %s finished after its lease expired", run.id)
        await self._forget(finished)
        await self._remember(finished)
        await self._notify(finished)
        return finished

    async def _give_up(self, run: Run, claim: Claim, reason: str) -> Run:
        """End a run that cannot be worked on. It is kept as failed, to look at or start again
        with ``python -m incidentpilot failed``."""
        if run.status is RunStatus.PENDING:
            run = run.move_to(RunStatus.RUNNING)
        failed = run.move_to(RunStatus.FAILED, reason)
        await self.store.save_run(failed)
        await self.queue.complete(claim)
        await self._forget(failed)
        await self._notify(failed)
        return failed

    async def _forget(self, run: Run) -> None:
        """What a run brought is deleted as soon as it has ended. If that fails it expires."""
        if self.forget is None or not run.is_terminal:
            return
        try:
            await self.forget(run.id)
        except Exception:
            logger.warning("could not delete what run %s brought", run.id, exc_info=True)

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

    async def run_forever(self, stop: asyncio.Event, *, drain_s: float = 0.0) -> int:
        """Work until ``stop`` is set; return how many runs this worker finished.

        Expired leases are recovered at start and then once per lease period. When ``stop`` is
        set during a run, the run gets ``drain_s`` seconds to finish; after that it is stopped
        and handed back to the queue at once, so another worker resumes it from its last
        checkpoint instead of waiting for the lease to expire (ADR-0049).
        """
        finished = 0
        next_recovery = next_upkeep = self.monotonic()
        beating = asyncio.create_task(self._beat_until(stop), name="worker-heartbeat")
        try:
            while not stop.is_set():
                try:
                    if self.monotonic() >= next_recovery:
                        if isinstance(self.store, DurableStateStore):
                            await self.store.dispatch(self.queue)
                        recovered = await self.queue.recover()
                        if recovered:
                            logger.info("put %d abandoned run(s) back on the queue", len(recovered))
                        next_recovery = self.monotonic() + self.lease_ttl_s
                    if self.monotonic() >= next_upkeep:
                        next_upkeep = self.monotonic() + UPKEEP_EVERY_S  # also after a failure
                        await self._tidy()
                    if await self._once_or_drain(stop, drain_s) is not None:
                        finished += 1
                except Exception:
                    logger.exception("worker error; carrying on with the next run")
                    await self.sleep(min(1.0, self.renew_every_s))
        finally:
            beating.cancel()
            await asyncio.gather(beating, return_exceptions=True)
            await self._gone()
        return finished

    async def _tidy(self) -> None:
        if self.upkeep is None:
            return
        try:
            await self.upkeep()
        except Exception:
            logger.warning("could not clear old rows away; trying again tomorrow", exc_info=True)

    async def _once_or_drain(self, stop: asyncio.Event, drain_s: float) -> Run | None:
        work = asyncio.create_task(self.run_once(), name="worker-run")
        stopped = asyncio.create_task(stop.wait(), name="worker-stop")
        try:
            await asyncio.wait({work, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                logger.info("stopping: the current run gets up to %.0f s to finish", drain_s)
                done, _ = await asyncio.wait({work}, timeout=drain_s)
                if not done:
                    work.cancel()
                    await asyncio.gather(work, return_exceptions=True)
                    logger.info("stopping: handed the unfinished run back to the queue")
                    return None
            return work.result()
        finally:
            stopped.cancel()
            if not work.done():
                work.cancel()
            await asyncio.gather(stopped, work, return_exceptions=True)

    async def _beat_until(self, stop: asyncio.Event) -> None:
        """Tell the heartbeat store this worker is alive, once per renewal period."""
        if self.heartbeats is None:
            return
        while not stop.is_set():
            try:
                await self.heartbeats.beat(self.worker_id, self.lease_ttl_s * 3)
            except Exception:
                logger.warning("could not record the heartbeat of %s", self.worker_id)
            await self.sleep(self.renew_every_s)

    async def _gone(self) -> None:
        if self.heartbeats is None:
            return
        try:
            await self.heartbeats.gone(self.worker_id)
        except Exception:
            logger.warning("could not remove the heartbeat of %s", self.worker_id)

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
