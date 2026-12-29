"""Worker: claim, lease keeping, completion, release and recovery, on in-memory adapters."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import pytest

from incidentpilot.adapters.memory import InMemoryRunQueue, InMemoryStateStore
from incidentpilot.domain.ports.run_queue import Claim
from incidentpilot.domain.run import Run, RunStatus, StepResult, StepState, StepStatus
from incidentpilot.orchestrator import LeaseLostError, UnknownActionError, Worker
from incidentpilot.orchestrator.worker import UPKEEP_EVERY_S
from tests.support.orchestration import ManualMonotonic, Recorder, harness, new_run, step


class SpyQueue(InMemoryRunQueue):
    """Records calls; ``renewals`` scripts what renew does (True, False or an exception)."""

    def __init__(self, monotonic: ManualMonotonic | None = None) -> None:
        super().__init__(monotonic=monotonic or ManualMonotonic())
        self.calls: list[tuple[object, ...]] = []
        self.renewals: list[bool | Exception] = []
        self.complete_result: bool | None = None

    async def claim(self, ttl_s: float, wait_s: float) -> Claim | None:
        self.calls.append(("claim", ttl_s, wait_s))
        return await super().claim(ttl_s, wait_s)

    async def renew(self, claim: Claim, ttl_s: float) -> bool:
        self.calls.append(("renew", claim.run_id, ttl_s))
        if self.renewals:
            outcome = self.renewals.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            if not outcome:
                return False
        return await super().renew(claim, ttl_s)

    async def complete(self, claim: Claim) -> bool:
        self.calls.append(("complete", claim.run_id))
        done = await super().complete(claim)
        return done if self.complete_result is None else self.complete_result

    async def release(self, claim: Claim) -> bool:
        self.calls.append(("release", claim.run_id))
        return await super().release(claim)

    async def recover(self) -> list[UUID]:
        self.calls.append(("recover",))
        return await super().recover()

    def names(self) -> list[object]:
        return [call[0] for call in self.calls]


async def tick(_: float) -> None:
    """The worker's sleep between renewals: yield once instead of waiting."""
    await asyncio.sleep(0)


def make(
    handler: Recorder | None = None,
    *,
    store: InMemoryStateStore | None = None,
    queue: SpyQueue | None = None,
    **kw: object,
) -> tuple[Worker, SpyQueue, InMemoryStateStore, Recorder]:
    h = harness(handler, store=store)
    spy = queue or SpyQueue()
    options: dict[str, object] = {"lease_ttl_s": 9.0, "wait_s": 0.0, "sleep": tick, **kw}
    worker = Worker(spy, h.store, h.scheduler, **options)  # type: ignore[arg-type]
    return worker, spy, h.store, h.handler


# ---------- construction ----------


def test_defaults_renew_three_times_per_lease() -> None:
    h = harness()
    worker = Worker(SpyQueue(), h.store, h.scheduler)
    assert worker.lease_ttl_s == 30.0
    assert worker.renew_every_s == 10.0
    assert worker.wait_s == 1.0


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"lease_ttl_s": 0.0}, "the lease must last longer than 0 s"),
        ({"lease_ttl_s": -1.0}, "the lease must last longer than 0 s"),
        ({"lease_ttl_s": 3.0, "renew_every_s": 3.0}, "renew the lease more often than it expires"),
        ({"lease_ttl_s": 3.0, "renew_every_s": 0.0}, "renew the lease more often than it expires"),
        ({"wait_s": -0.1}, "waiting time cannot be negative"),
    ],
)
def test_bad_settings_are_rejected(options: dict[str, Any], message: str) -> None:
    h = harness()
    with pytest.raises(ValueError, match=f"^{message}$"):
        Worker(SpyQueue(), h.store, h.scheduler, **options)


def test_edge_settings_are_accepted() -> None:
    worker, *_ = make(lease_ttl_s=3.0, renew_every_s=2.999, wait_s=0.0)
    assert worker.renew_every_s == 2.999
    assert worker.wait_s == 0.0
    short, *_ = make(lease_ttl_s=0.5, renew_every_s=0.2)
    assert (short.lease_ttl_s, short.renew_every_s) == (0.5, 0.2)


# ---------- submit and run_once ----------


async def test_submit_saves_before_queueing() -> None:
    worker, queue, store, _ = make()
    run = new_run(step("a"))
    await worker.submit(run)
    assert store.runs[run.id] == run
    assert list(queue.pending) == [run.id]


async def test_submit_queues_nothing_when_the_save_fails() -> None:
    class BrokenStore(InMemoryStateStore):
        async def save_run(self, run: Run) -> None:
            raise OSError("disk full")

    worker, queue, _, _ = make(store=BrokenStore())
    with pytest.raises(OSError, match="disk full"):
        await worker.submit(new_run(step("a")))
    assert list(queue.pending) == []


async def test_nothing_to_do_returns_none() -> None:
    worker, queue, _, _ = make(lease_ttl_s=7.0, wait_s=0.25)
    assert await worker.run_once() is None
    assert queue.calls == [("claim", 7.0, 0.25)]


async def test_a_claimed_run_is_executed_and_completed() -> None:
    worker, queue, store, handler = make()
    run = new_run(step("a"), step("b", "a"))
    await worker.submit(run)
    finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert store.runs[run.id] == finished
    assert handler.calls == [("a", 1), ("b", 1)]
    assert queue.names()[-1] == "complete"
    assert queue.processing == []
    assert queue.leases == {}


async def test_a_queued_run_that_was_never_saved_is_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker, queue, _, handler = make()
    ghost = UUID(int=1)
    await queue.enqueue(ghost)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.worker"):
        assert await worker.run_once() is None
    assert ("complete", ghost) in queue.calls
    assert queue.processing == []
    assert handler.calls == []
    assert f"run {ghost} was queued but never saved; dropping it" in caplog.messages


async def test_finished_and_waiting_runs_leave_the_queue_untouched() -> None:
    worker, queue, _, handler = make()
    done = new_run(step("a")).move_to(RunStatus.RUNNING).move_to(RunStatus.SUCCEEDED)
    waiting = new_run(step("a")).move_to(RunStatus.RUNNING).move_to(RunStatus.WAITING_APPROVAL)
    for run in (done, waiting):
        await worker.submit(run)
        assert await worker.run_once() == run
    assert handler.calls == []
    assert queue.processing == []


async def test_a_resumed_run_reuses_stored_results() -> None:
    store = InMemoryStateStore()
    worker, _, _, handler = make(store=store)
    run = new_run(step("a"), step("b", "a")).move_to(RunStatus.RUNNING)
    run = run.with_step("a", StepState(status=StepStatus.RUNNING, attempts=1))
    await store.put_step_result(run.idempotency_key("a"), StepResult(output={"cached": True}))
    await worker.submit(run)
    finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.steps["a"].output == {"cached": True}
    assert handler.calls == [("b", 1)]


# ---------- the lease ----------


async def test_the_lease_is_renewed_while_a_step_runs() -> None:
    worker, queue, _, _ = make(Recorder(script={"a": [0.05]}), lease_ttl_s=6.0)
    run = new_run(step("a"))
    await worker.submit(run)
    assert await worker.run_once() is not None
    renewals = [call for call in queue.calls if call[0] == "renew"]
    assert len(renewals) >= 2
    assert set(renewals) == {("renew", run.id, 6.0)}


async def test_renewals_wait_between_calls() -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        await asyncio.sleep(0)

    worker, _, _, _ = make(Recorder(script={"a": [0.02]}), sleep=sleep, lease_ttl_s=6.0)
    await worker.submit(new_run(step("a")))
    await worker.run_once()
    assert waits
    assert set(waits) == {2.0}


async def test_a_lost_lease_stops_the_run_and_leaves_it_for_recovery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = ManualMonotonic()
    worker, queue, store, handler = make(Recorder(script={"a": [30.0]}), queue=SpyQueue(clock))
    queue.renewals = [False]
    run = new_run(step("a"))
    await worker.submit(run)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.worker"):
        assert await worker.run_once() is None
    assert f"lost the lease on run {run.id}; another worker will resume it" in caplog.messages
    assert "complete" not in queue.names()
    assert "release" not in queue.names()
    assert queue.processing == [run.id]
    assert store.runs[run.id].status is RunStatus.RUNNING
    assert handler.calls == [("a", 1)]
    clock.advance(10)
    assert await queue.recover() == [run.id]


async def test_one_failed_renewal_is_retried(caplog: pytest.LogCaptureFixture) -> None:
    worker, queue, _, _ = make(Recorder(script={"a": [0.05]}))
    queue.renewals = [ConnectionError("redis blip")]
    run = new_run(step("a"))
    await worker.submit(run)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.worker"):
        finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert f"could not renew the lease on run {run.id}" in caplog.messages
    record = next(r for r in caplog.records if r.message.startswith("could not renew"))
    assert record.exc_info
    assert isinstance(record.exc_info[1], ConnectionError)
    assert [c[0] for c in queue.calls].count("renew") >= 2


async def test_finishing_after_the_lease_expired_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker, queue, _, _ = make()
    queue.complete_result = False
    run = new_run(step("a"))
    await worker.submit(run)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.worker"):
        finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert f"run {run.id} finished after its lease expired" in caplog.messages


def test_lease_lost_error_names_the_run() -> None:
    claim = Claim(run_id=UUID(int=5), token="t")  # noqa: S106 - a lease id
    error = LeaseLostError(claim)
    assert error.claim is claim
    assert str(error) == f"lost the lease on run {claim.run_id}"


# ---------- stopping and errors ----------


async def test_cancelling_a_worker_gives_the_run_back() -> None:
    worker, queue, _, handler = make(Recorder(script={"a": [30.0]}))
    first, second = new_run(step("a")), new_run(step("a"))
    await worker.submit(first)
    await worker.submit(second)
    task = asyncio.create_task(worker.run_once())
    while not handler.calls:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ("release", first.id) in queue.calls
    assert list(queue.pending) == [first.id, second.id]
    assert queue.leases == {}


async def test_a_bug_takes_the_run_off_the_queue_and_is_raised() -> None:
    worker, queue, _, _ = make()
    run = new_run(step("a", action="missing"))
    await worker.submit(run)
    with pytest.raises(UnknownActionError):
        await worker.run_once()
    assert ("complete", run.id) in queue.calls
    assert "release" not in queue.names()
    assert queue.processing == []
    assert list(queue.pending) == []


async def test_run_forever_works_until_stopped_and_counts_runs() -> None:
    worker, queue, store, _ = make()
    runs = [new_run(step("a")) for _ in range(3)]
    for run in runs:
        await worker.submit(run)
    stop = asyncio.Event()

    async def stopper() -> None:
        while not all(store.runs[r.id].is_terminal for r in runs):
            await asyncio.sleep(0)
        stop.set()

    finished, _ = await asyncio.gather(worker.run_forever(stop), stopper())
    assert finished == 3
    assert queue.names()[0] == "recover"


async def test_run_forever_does_nothing_when_already_stopped() -> None:
    worker, queue, _, _ = make()
    stop = asyncio.Event()
    stop.set()
    assert await worker.run_forever(stop) == 0
    assert queue.calls == []


async def test_run_forever_recovers_once_per_lease_period(caplog: pytest.LogCaptureFixture) -> None:
    clock = ManualMonotonic()
    queue = SpyQueue(clock)
    worker, _, _, _ = make(queue=queue, monotonic=clock, lease_ttl_s=9.0)
    stop = asyncio.Event()
    abandoned = new_run(step("a"))
    await worker.submit(abandoned)
    await queue.claim(1.0, 0)  # a worker that then died
    loops = 0

    async def claim(ttl_s: float, wait_s: float) -> Claim | None:
        nonlocal loops
        loops += 1
        if loops == 1:
            assert queue.names().count("recover") == 1
            clock.advance(8.9)
        elif loops == 2:
            assert queue.names().count("recover") == 1
            clock.advance(0.1)
        else:
            stop.set()
        await asyncio.sleep(0)
        return None

    queue.claim = claim  # type: ignore[method-assign]
    with caplog.at_level(logging.INFO, logger="incidentpilot.worker"):
        await worker.run_forever(stop)
    assert queue.names().count("recover") == 2
    # The first recovery came while the dead worker's lease was live, the second after it ran out.
    assert caplog.messages.count("put 1 abandoned run(s) back on the queue") == 1
    assert list(queue.pending) == [abandoned.id]


async def test_run_forever_reports_recovered_runs(caplog: pytest.LogCaptureFixture) -> None:
    clock = ManualMonotonic()
    queue = SpyQueue(clock)
    worker, _, _, _ = make(queue=queue, monotonic=clock)
    run = new_run(step("a"))
    await worker.submit(run)
    await queue.claim(1.0, 0)
    clock.advance(2)
    stop = asyncio.Event()

    async def claim(ttl_s: float, wait_s: float) -> Claim | None:
        stop.set()
        return None

    queue.claim = claim  # type: ignore[method-assign]
    with caplog.at_level(logging.INFO, logger="incidentpilot.worker"):
        await worker.run_forever(stop)
    assert "put 1 abandoned run(s) back on the queue" in caplog.messages
    assert list(queue.pending) == [run.id]


async def test_run_forever_survives_a_failing_run(caplog: pytest.LogCaptureFixture) -> None:
    worker, _, store, _ = make()
    bad = new_run(step("a", action="missing"))
    good = new_run(step("a"))
    await worker.submit(bad)
    await worker.submit(good)
    stop = asyncio.Event()

    async def stopper() -> None:
        while not store.runs[good.id].is_terminal:
            await asyncio.sleep(0)
        stop.set()

    with caplog.at_level(logging.ERROR, logger="incidentpilot.worker"):
        finished, _ = await asyncio.gather(worker.run_forever(stop), stopper())
    assert finished == 1
    assert "worker error; carrying on with the next run" in caplog.messages


async def test_checkpoint_outage_requeues_once() -> None:
    class Flaky(InMemoryStateStore):
        async def save_run(self, run: Run) -> None:
            if self.saves == 1:
                self.saves += 1
                raise ConnectionError
            await super().save_run(run)

    worker, queue, _, _ = make(store=Flaky())
    run = new_run(step("a"))
    await worker.submit(run)
    with pytest.raises(ConnectionError):
        await worker.run_once()
    assert ("release", run.id) in queue.calls
    result = await worker.run_once()
    assert result
    assert result.status is RunStatus.SUCCEEDED


# ---------- runs that take their worker down (ADR-0065) ----------


async def test_a_run_that_keeps_losing_its_worker_is_given_up() -> None:
    clock = ManualMonotonic()
    worker, queue, store, handler = make(queue=SpyQueue(clock))
    run = new_run(step("a"))
    await worker.submit(run)
    for _ in range(3):  # the process dies: nobody completes or releases the claim
        assert await queue.claim(9.0, 0) is not None
        clock.advance(10)
        assert await queue.recover() == [run.id]

    failed = await worker.run_once()

    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert failed.reason == "3 workers stopped while running it"
    assert store.runs[run.id] == failed
    assert handler.calls == []
    assert await queue.waiting() == 0
    assert queue.processing == []


async def test_a_run_that_lost_two_workers_still_runs() -> None:
    clock = ManualMonotonic()
    worker, queue, _, _ = make(queue=SpyQueue(clock))
    await worker.submit(new_run(step("a")))
    for _ in range(2):
        await queue.claim(9.0, 0)
        clock.advance(10)
        await queue.recover()
    finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED


async def test_old_rows_are_cleared_away_once_a_day_and_a_failure_does_not_stop_the_work(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = ManualMonotonic()
    worker, queue, _, _ = make(monotonic=clock)
    stop, tidied, loops = asyncio.Event(), 0, 0

    async def upkeep() -> None:
        nonlocal tidied
        tidied += 1
        raise RuntimeError

    async def claim(ttl_s: float, wait_s: float) -> None:
        nonlocal loops
        loops += 1
        if loops == 2:
            assert tidied == 1
            clock.advance(UPKEEP_EVERY_S)
        elif loops == 3:
            assert tidied == 2
            stop.set()

    worker.upkeep = upkeep
    queue.claim = claim  # type: ignore[method-assign]
    assert await worker.run_forever(stop) == 0
    assert tidied == 2
    assert "trying again tomorrow" in caplog.text
