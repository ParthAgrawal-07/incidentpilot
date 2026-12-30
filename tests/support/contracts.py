"""Contract tests every StateStore, RunQueue, RunEventLog and LLMClient adapter must pass.

Each contract is a mixin. A test module subclasses it as ``Test<Adapter>`` and provides the
fixtures: unit tests run the contracts on the in-memory adapters, integration tests on
Postgres and Redis, so both behave the same way.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from incidentpilot.domain.budget import Budget, Usage
from incidentpilot.domain.events import StepStarted
from incidentpilot.domain.findings import Evidence, Finding, RootCauseCategory
from incidentpilot.domain.llm import LLMError
from incidentpilot.domain.ports.demo_board import DemoBoard
from incidentpilot.domain.ports.event_log import RunEventLog
from incidentpilot.domain.ports.idempotency import IdempotencyStore
from incidentpilot.domain.ports.llm_client import LLMClient
from incidentpilot.domain.ports.request_counter import RequestCounter
from incidentpilot.domain.ports.run_queue import Claim, RunQueue
from incidentpilot.domain.ports.state_store import StateStore
from incidentpilot.domain.run import RunStatus, StepResult, StepState, StepStatus
from tests.support.llm import Plan, plan_request
from tests.support.orchestration import new_run, step

Advance = Callable[[float], Awaitable[None]]

TTL = 0.3  # lease length used by the queue contract; `advance` moves past it


def finding(step_id: str = "logs") -> Finding:
    evidence = Evidence(
        source="loki",
        query='{service="payments"} |= "error"',
        summary="500 errors after 09:02",
        observed_at=datetime(2026, 12, 21, 9, 3, tzinfo=UTC),
    )
    return Finding(
        step_id=step_id,
        claim="payments returns 500s",
        service="payments",
        category=RootCauseCategory.CODE_CHANGE,
        confidence=0.8,
        evidence=(evidence,),
    )


class StateStoreContract:
    """Fixture needed: ``store`` (an empty StateStore)."""

    async def test_unknown_run_loads_as_none(self, store: StateStore) -> None:
        assert await store.load_run(uuid4()) is None

    async def test_run_round_trips_with_every_field(self, store: StateStore) -> None:
        run = new_run(
            step("metrics"),
            step("logs", "metrics", inputs={"query": "rate(x[5m])", "limit": 5, "tags": ["a"]}),
            budget=Budget(max_tokens=1000, max_cost_usd=Decimal("0.25"), max_steps=9),
        )
        run = run.move_to(RunStatus.RUNNING).charge(
            Usage(tokens=120, cost_usd=Decimal("0.0042"), steps=1, wall_s=1.5)
        )
        run = run.with_step(
            "metrics",
            StepState(
                status=StepStatus.SUCCEEDED,
                attempts=2,
                output={"p95_ms": 840.5, "nested": {"ok": True, "none": None}},
                findings=(finding("metrics"),),
            ),
        )
        await store.save_run(run)
        assert await store.load_run(run.id) == run

    async def test_saving_again_replaces_the_run(self, store: StateStore) -> None:
        run = new_run(step("a"))
        await store.save_run(run)
        running = run.move_to(RunStatus.RUNNING)
        await store.save_run(running)
        assert await store.load_run(run.id) == running

    async def test_runs_are_kept_apart(self, store: StateStore) -> None:
        first, second = new_run(step("a")), new_run(step("b"))
        await store.save_run(first)
        await store.save_run(second)
        assert await store.load_run(first.id) == first
        assert await store.load_run(second.id) == second

    async def test_many_runs_load_whole_and_in_the_order_asked_for(self, store: StateStore) -> None:
        runs = []
        for n in range(3):
            run = new_run(step("logs"), step("critic", "logs")).move_to(RunStatus.RUNNING)
            done = StepState(
                status=StepStatus.SUCCEEDED, attempts=1, output={"n": n}, findings=(finding(),)
            )
            runs.append(run.with_step("logs", done))
            await store.save_run(runs[-1])
        wanted = [runs[2].id, uuid4(), runs[0].id]
        assert await store.load_runs(wanted) == [runs[2], runs[0]]
        assert await store.load_runs([]) == []

        changed = (await store.load_runs([runs[1].id]))[0].move_to(RunStatus.SUCCEEDED)
        await store.save_run(changed)
        assert await store.load_run(changed.id) == changed

    async def test_unknown_step_result_is_none(self, store: StateStore) -> None:
        assert await store.get_step_result("nope:a") is None

    async def test_step_result_round_trips(self, store: StateStore) -> None:
        result = StepResult(output={"rows": [1, 2.5, "x"]}, findings=(finding(),))
        await store.put_step_result("run:logs", result)
        assert await store.get_step_result("run:logs") == result

    async def test_the_first_result_for_a_key_wins(self, store: StateStore) -> None:
        await store.put_step_result("run:a", StepResult(output={"n": 1}))
        await store.put_step_result("run:a", StepResult(output={"n": 2}))
        assert await store.get_step_result("run:a") == StepResult(output={"n": 1})

    async def test_racing_writers_agree_on_one_result(self, store: StateStore) -> None:
        results = [StepResult(output={"n": n}) for n in range(10)]
        await asyncio.gather(*(store.put_step_result("run:race", r) for r in results))
        kept = await store.get_step_result("run:race")
        assert kept in results
        assert await store.get_step_result("run:race") == kept


class RunQueueContract:
    """Fixtures needed: ``queue`` (an empty RunQueue) and ``advance`` (lets time pass)."""

    async def test_an_empty_queue_has_nothing_to_claim(self, queue: RunQueue) -> None:
        assert await queue.claim(TTL, wait_s=0) is None
        assert await queue.claim(TTL, wait_s=0.05) is None

    async def test_runs_are_claimed_in_order(self, queue: RunQueue) -> None:
        ids = [uuid4() for _ in range(3)]
        for run_id in ids:
            await queue.enqueue(run_id)
        claims = [await queue.claim(TTL, wait_s=0) for _ in ids]
        assert [c.run_id for c in claims if c] == ids
        assert len({c.token for c in claims if c}) == 3

    async def test_a_claimed_run_is_not_handed_out_again(self, queue: RunQueue) -> None:
        await queue.enqueue(uuid4())
        assert await queue.claim(TTL, wait_s=0) is not None
        assert await queue.claim(TTL, wait_s=0) is None

    async def test_claim_waits_for_work(self, queue: RunQueue) -> None:
        run_id = uuid4()

        async def later() -> None:
            await asyncio.sleep(0.05)
            await queue.enqueue(run_id)

        _, claim = await asyncio.gather(later(), queue.claim(TTL, wait_s=2))
        assert claim is not None
        assert claim.run_id == run_id

    async def test_completing_removes_the_run(self, queue: RunQueue, advance: Advance) -> None:
        await queue.enqueue(uuid4())
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        assert await queue.complete(claim) is True
        assert await queue.complete(claim) is False
        await advance(TTL * 2)
        assert await queue.recover() == []
        assert await queue.claim(TTL, wait_s=0) is None

    async def test_renewing_needs_the_right_token(self, queue: RunQueue, advance: Advance) -> None:
        await queue.enqueue(uuid4())
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        forged = Claim(run_id=claim.run_id, token="someone-else")  # noqa: S106 - a lease id
        assert await queue.renew(forged, TTL) is False
        assert await queue.complete(forged) is False
        assert await queue.release(forged) is False
        assert await queue.renew(claim, TTL) is True

    async def test_renewing_keeps_the_lease(self, queue: RunQueue, advance: Advance) -> None:
        await queue.enqueue(uuid4())
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        for _ in range(3):
            await advance(TTL * 0.6)
            assert await queue.renew(claim, TTL) is True
        assert await queue.recover() == []
        assert await queue.complete(claim) is True

    async def test_an_expired_lease_is_recovered(self, queue: RunQueue, advance: Advance) -> None:
        run_id = uuid4()
        await queue.enqueue(run_id)
        stale = await queue.claim(TTL, wait_s=0)
        assert stale is not None
        await advance(TTL * 2)
        assert await queue.renew(stale, TTL) is False
        assert await queue.recover() == [run_id]
        assert await queue.recover() == []
        fresh = await queue.claim(TTL, wait_s=0)
        assert fresh is not None
        assert fresh.run_id == run_id
        assert fresh.token != stale.token
        assert await queue.complete(stale) is False
        assert await queue.complete(fresh) is True

    async def test_each_lost_lease_is_counted_until_the_run_is_completed(
        self, queue: RunQueue, advance: Advance
    ) -> None:
        run_id = uuid4()
        await queue.enqueue(run_id)
        for lost in range(3):
            claim = await queue.claim(TTL, wait_s=0)
            assert claim is not None
            assert claim.lost == lost
            await advance(TTL * 2)
            assert await queue.recover() == [run_id]
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        assert await queue.release(claim) is True  # handed back in good order: not lost
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        assert claim.lost == 3
        assert await queue.complete(claim) is True
        await queue.enqueue(run_id)
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        assert claim.lost == 0

    async def test_only_unclaimed_runs_are_waiting(self, queue: RunQueue) -> None:
        assert await queue.waiting() == 0
        await queue.enqueue(uuid4())
        await queue.enqueue(uuid4())
        assert await queue.waiting() == 2
        await queue.claim(TTL, wait_s=0)
        assert await queue.waiting() == 1

    async def test_recover_leaves_live_leases_alone(
        self, queue: RunQueue, advance: Advance
    ) -> None:
        old, new = uuid4(), uuid4()
        await queue.enqueue(old)
        await queue.enqueue(new)
        expiring = await queue.claim(TTL, wait_s=0)
        await advance(TTL * 2)
        live = await queue.claim(TTL, wait_s=0)
        assert expiring is not None
        assert live is not None
        assert await queue.recover() == [old]
        assert await queue.complete(live) is True

    async def test_release_puts_the_run_first_in_line(self, queue: RunQueue) -> None:
        first, second = uuid4(), uuid4()
        await queue.enqueue(first)
        await queue.enqueue(second)
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        assert await queue.release(claim) is True
        assert await queue.release(claim) is False
        again = await queue.claim(TTL, wait_s=0)
        assert again is not None
        assert again.run_id == first

    async def _claimed(self, queue: RunQueue) -> Claim:
        claim = await queue.claim(TTL, wait_s=0)
        assert claim is not None
        return claim

    async def test_urgent_runs_go_first_but_never_keep_the_others_out(
        self, queue: RunQueue
    ) -> None:
        others = [uuid4() for _ in range(2)]
        urgent = [uuid4() for _ in range(7)]
        for run_id in others:
            await queue.enqueue(run_id)
        for run_id in urgent:
            await queue.enqueue(run_id, urgent=True)
        assert await queue.waiting() == 9
        order = [(await self._claimed(queue)).run_id for _ in range(9)]
        assert order == [*urgent[:3], others[0], *urgent[3:6], others[1], urgent[6]]
        assert await queue.claim(TTL, wait_s=0) is None

    async def test_an_urgent_run_that_comes_back_is_still_urgent(
        self, queue: RunQueue, advance: Advance
    ) -> None:
        urgent, other = uuid4(), uuid4()
        await queue.enqueue(urgent, urgent=True)
        await queue.enqueue(other)
        claim = await self._claimed(queue)
        assert await queue.release(claim) is True
        claim = await self._claimed(queue)
        assert claim.run_id == urgent
        await advance(TTL * 2)
        assert await queue.recover() == [urgent]
        claim = await self._claimed(queue)
        assert claim.run_id == urgent
        assert await queue.complete(claim) is True
        await queue.enqueue(urgent)  # the same id again, not urgent this time
        assert (await self._claimed(queue)).run_id == other
        assert (await self._claimed(queue)).run_id == urgent

    async def test_a_duplicate_of_a_held_run_is_dropped(self, queue: RunQueue) -> None:
        run_id = uuid4()
        await queue.enqueue(run_id)
        await queue.enqueue(run_id)
        held = await queue.claim(TTL, wait_s=0)
        assert held is not None
        assert await queue.claim(TTL, wait_s=0) is None
        assert await queue.complete(held) is True
        assert await queue.claim(TTL, wait_s=0) is None
        assert await queue.recover() == []


ScriptedLLM = Callable[[list[str]], LLMClient]
"""Build a client whose successive ``complete`` calls succeed ("ok") or fail ("fail")."""


class IdempotencyStoreContract:
    """Fixtures needed: ``idem`` (an empty IdempotencyStore) and ``advance`` (lets time pass)."""

    async def test_the_first_caller_stores_its_value(self, idem: IdempotencyStore) -> None:
        assert await idem.remember("k", "run-1", TTL) is None
        assert await idem.remember("k", "run-2", TTL) == "run-1"
        assert await idem.remember("other", "run-3", TTL) is None

    async def test_one_of_many_racing_callers_wins(self, idem: IdempotencyStore) -> None:
        answers = await asyncio.gather(*(idem.remember("k", f"v{i}", TTL) for i in range(10)))
        winners = [i for i, answer in enumerate(answers) if answer is None]
        assert len(winners) == 1
        assert set(answers) == {None, f"v{winners[0]}"}

    async def test_keys_expire(self, idem: IdempotencyStore, advance: Advance) -> None:
        await idem.remember("k", "old", TTL)
        await advance(TTL * 2)
        assert await idem.remember("k", "new", TTL) is None

    async def test_forget_removes_only_its_own_value(self, idem: IdempotencyStore) -> None:
        await idem.remember("k", "mine", TTL)
        await idem.forget("k", "someone else's")
        assert await idem.remember("k", "x", TTL) == "mine"
        await idem.forget("k", "mine")
        assert await idem.remember("k", "x", TTL) is None
        await idem.forget("missing", "x")


def started(run_id: UUID, n: int) -> StepStarted:
    return StepStarted(
        run_id=run_id, at=datetime(2026, 12, 21, 9, n, tzinfo=UTC), step_id=f"s{n}", attempt=1
    )


class RunEventLogContract:
    """Fixture needed: ``log`` (an empty RunEventLog keeping at most 5 events per run)."""

    async def test_reads_a_run_in_order_and_only_that_run(self, log: RunEventLog) -> None:
        run, other = uuid4(), uuid4()
        for n in range(3):
            await log.publish(started(run, n))
        await log.publish(started(other, 9))
        read = await log.read(run)
        assert [e.event for e in read] == [started(run, n) for n in range(3)]
        assert len({e.id for e in read}) == 3
        assert await log.read(uuid4()) == []

    async def test_reads_after_an_id(self, log: RunEventLog) -> None:
        run = uuid4()
        for n in range(3):
            await log.publish(started(run, n))
        first = await log.read(run)
        rest = await log.read(run, first[0].id)
        assert [e.event for e in rest] == [started(run, 1), started(run, 2)]
        assert await log.read(run, first[-1].id) == []

    @pytest.mark.parametrize("cursor", ["not-an-id", "²", "9" * 5000, "18446744073709551616"])
    async def test_an_unknown_id_reads_from_the_start(self, log: RunEventLog, cursor: str) -> None:
        run = uuid4()
        await log.publish(started(run, 0))
        assert [e.event for e in await log.read(run, cursor)] == [started(run, 0)]

    async def test_waits_for_the_next_event(self, log: RunEventLog) -> None:
        run = uuid4()
        await log.publish(started(run, 0))
        (first,) = await log.read(run)

        async def later() -> None:
            await asyncio.sleep(0.05)
            await log.publish(started(run, 1))

        task = asyncio.create_task(later())
        read = await log.read(run, first.id, wait_s=5)
        await task
        assert [e.event for e in read] == [started(run, 1)]

    async def test_a_wait_with_no_news_returns_nothing(self, log: RunEventLog) -> None:
        run = uuid4()
        assert await log.read(run, wait_s=0.05) == []

    async def test_a_submillisecond_wait_is_bounded(self, log: RunEventLog) -> None:
        assert await asyncio.wait_for(log.read(uuid4(), wait_s=0.0001), 1) == []

    async def test_keeps_only_the_latest_events_of_a_long_run(self, log: RunEventLog) -> None:
        run = uuid4()
        for n in range(20):
            await log.publish(started(run, n))
        read = await log.read(run)
        assert 5 <= len(read) < 20
        assert read[-1].event == started(run, 19)


class LLMClientContract:
    """What every LLMClient must do, whatever the provider. Needs a ``scripted`` fixture."""

    async def test_a_reply_is_an_instance_of_the_requested_schema(
        self, scripted: ScriptedLLM
    ) -> None:
        response = await scripted(["ok"]).complete(plan_request())

        assert isinstance(response.value, Plan)

    async def test_the_answering_model_is_the_last_attempt_and_it_succeeded(
        self, scripted: ScriptedLLM
    ) -> None:
        response = await scripted(["ok"]).complete(plan_request())

        assert response.attempts
        assert response.attempts[-1].outcome == "ok"
        assert response.attempts[-1].model == response.model

    async def test_spend_adds_up_over_attempts_and_is_never_negative(
        self, scripted: ScriptedLLM
    ) -> None:
        response = await scripted(["ok"]).complete(plan_request())

        assert response.usage.total_tokens >= 0
        assert response.cost_usd >= 0
        assert response.cost_usd == sum((a.cost_usd for a in response.attempts), Decimal(0))

    async def test_a_call_that_cannot_succeed_raises_an_llm_error(
        self, scripted: ScriptedLLM
    ) -> None:
        with pytest.raises(LLMError):
            await scripted(["fail"]).complete(plan_request())

    async def test_one_failure_does_not_poison_the_next_call(self, scripted: ScriptedLLM) -> None:
        client = scripted(["fail", "ok"])

        with pytest.raises(LLMError):
            await client.complete(plan_request())
        response = await client.complete(plan_request())

        assert isinstance(response.value, Plan)

    async def test_the_request_is_left_unchanged(self, scripted: ScriptedLLM) -> None:
        request = plan_request(max_tokens=321)
        before = request.model_dump()

        await scripted(["ok"]).complete(request)

        assert request.model_dump() == before


class RequestCounterContract:
    """What every RequestCounter must do. Needs ``counter`` and ``advance`` fixtures."""

    async def test_counts_up_within_the_window(self, counter: RequestCounter) -> None:
        assert [(await counter.hit("a", 30)).seen for _ in range(3)] == [1, 2, 3]

    async def test_keys_are_counted_apart(self, counter: RequestCounter) -> None:
        await counter.hit("a", 30)
        assert (await counter.hit("b", 30)).seen == 1

    async def test_the_window_starts_with_the_first_hit_and_is_not_extended(
        self, counter: RequestCounter, advance: Advance
    ) -> None:
        first = await counter.hit("a", 0.4)
        await advance(0.2)
        second = await counter.hit("a", 0.4)
        assert 0 < second.resets_in_s < first.resets_in_s <= 0.4
        await advance(0.3)
        assert (await counter.hit("a", 0.4)).seen == 1

    async def test_hits_at_the_same_time_are_all_counted(self, counter: RequestCounter) -> None:
        counts = await asyncio.gather(*(counter.hit("a", 30) for _ in range(20)))
        assert sorted(c.seen for c in counts) == list(range(1, 21))


class DemoBoardContract:
    """What every DemoBoard must do. Needs ``board`` and ``advance`` fixtures."""

    async def test_an_empty_board_says_nothing(self, board: DemoBoard) -> None:
        assert await board.read() is None

    async def test_the_last_text_is_what_everyone_reads(self, board: DemoBoard) -> None:
        await board.write("first", 30)
        await board.write("breaking: é", 30)
        assert await board.read() == "breaking: é"

    async def test_a_text_disappears_after_its_time(
        self, board: DemoBoard, advance: Advance
    ) -> None:
        await board.write("old", 0.2)
        await advance(0.4)
        assert await board.read() is None
