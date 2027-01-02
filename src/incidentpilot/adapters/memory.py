"""In-memory adapters used by unit tests and local runs."""

import asyncio
import time
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from uuid import UUID, uuid4

from incidentpilot.adapters.event_ids import unsigned_component
from incidentpilot.domain.accounts import Account, Device, StartedRun
from incidentpilot.domain.events import RunEvent
from incidentpilot.domain.flags import Flag
from incidentpilot.domain.models import Incident
from incidentpilot.domain.paging import Mark
from incidentpilot.domain.ports.event_log import LoggedEvent
from incidentpilot.domain.ports.run_queue import MOST_URGENT_IN_A_ROW, Claim
from incidentpilot.domain.run import Run, StepResult


class InMemoryIncidentRepository:
    """Dictionary-backed IncidentRepository. Not thread-safe; tests only."""

    def __init__(self) -> None:
        self._items: dict[UUID, Incident] = {}

    def save(self, incident: Incident) -> None:
        self._items[incident.id] = incident

    def get(self, incident_id: UUID) -> Incident | None:
        return self._items.get(incident_id)


class InMemoryStateStore:
    """Dictionary-backed StateStore. Keeps the last version of each run; tests and local runs."""

    def __init__(self) -> None:
        self.runs: dict[UUID, Run] = {}
        self.results: dict[str, StepResult] = {}
        self.saves = 0

    async def save_run(self, run: Run) -> None:
        self.runs[run.id] = run
        self.saves += 1

    async def load_run(self, run_id: UUID) -> Run | None:
        return self.runs.get(run_id)

    async def load_runs(self, run_ids: Sequence[UUID]) -> list[Run]:
        return [self.runs[run_id] for run_id in run_ids if run_id in self.runs]

    async def get_step_result(self, key: str) -> StepResult | None:
        return self.results.get(key)

    async def put_step_result(self, key: str, result: StepResult) -> None:
        self.results.setdefault(key, result)


class InMemoryEventSink:
    """Collects events in a list, in the order they were published."""

    def __init__(self) -> None:
        self.events: list[RunEvent] = []

    async def publish(self, event: RunEvent) -> None:
        self.events.append(event)

    def kinds(self) -> list[str]:
        return [event.kind for event in self.events]


class InMemoryRunEventLog:
    """RunEventLog for local mode and tests: one process, bounded memory.

    Keeps the last ``max_events`` events of each of the last ``max_runs`` runs. Ids are the
    event's position in its run, counted from 1, so they stay valid after trimming.
    """

    def __init__(self, *, max_events: int = 2000, max_runs: int = 200) -> None:
        self._runs: dict[UUID, deque[tuple[int, RunEvent]]] = {}
        self._counts: dict[UUID, int] = {}
        self._max_events = max_events
        self._max_runs = max_runs
        self._changed = asyncio.Condition()

    async def publish(self, event: RunEvent) -> None:
        log = self._runs.get(event.run_id)
        if log is None:
            while len(self._runs) >= self._max_runs:
                oldest = next(iter(self._runs))
                del self._runs[oldest]
                del self._counts[oldest]
            log = self._runs[event.run_id] = deque(maxlen=self._max_events)
        count = self._counts.get(event.run_id, 0) + 1
        self._counts[event.run_id] = count
        log.append((count, event))
        async with self._changed:
            self._changed.notify_all()

    async def read(
        self, run_id: UUID, after: str | None = None, *, wait_s: float = 0.0
    ) -> list[LoggedEvent]:
        start = _position(after)
        found = self._after(run_id, start)
        if found or wait_s <= 0:
            return found
        async with self._changed:
            try:
                await asyncio.wait_for(
                    self._changed.wait_for(lambda: bool(self._after(run_id, start))), wait_s
                )
            except TimeoutError:
                return []
        return self._after(run_id, start)

    def _after(self, run_id: UUID, start: int) -> list[LoggedEvent]:
        return [LoggedEvent(str(n), event) for n, event in self._runs.get(run_id, ()) if n > start]


def _position(after: str | None) -> int:
    """An id from this log as a number; anything else reads from the start."""
    return (unsigned_component(after) or 0) if after is not None else 0


class InMemoryRunQueue:
    """RunQueue for tests and single-process runs, with the same rules as the Redis queue.

    ``monotonic`` is the clock leases expire by, so tests can move time on instead of waiting.
    """

    def __init__(
        self,
        monotonic: Callable[[], float] = time.monotonic,
        new_token: Callable[[], str] = lambda: uuid4().hex,
    ) -> None:
        self.pending: deque[UUID] = deque()
        self.urgent: deque[UUID] = deque()
        self._urgent_ids: set[UUID] = set()
        self._in_a_row = 0
        self.processing: list[UUID] = []
        self.leases: dict[UUID, tuple[str, float]] = {}
        self.lost: dict[UUID, int] = {}
        self._monotonic = monotonic
        self._new_token = new_token
        self._arrived = asyncio.Event()

    async def enqueue(self, run_id: UUID, *, urgent: bool = False) -> None:
        if urgent:
            self._urgent_ids.add(run_id)
        self._line(run_id).append(run_id)
        self._arrived.set()

    def _line(self, run_id: UUID) -> deque[UUID]:
        return self.urgent if run_id in self._urgent_ids else self.pending

    def _next(self) -> UUID | None:
        others_turn = self._in_a_row >= MOST_URGENT_IN_A_ROW and self.pending
        if self.urgent and not others_turn:
            self._in_a_row += 1
            return self.urgent.popleft()
        self._in_a_row = 0
        return self.pending.popleft() if self.pending else None

    async def claim(self, ttl_s: float, wait_s: float) -> Claim | None:
        if not (self.pending or self.urgent) and wait_s > 0:
            self._arrived.clear()
            try:
                async with asyncio.timeout(wait_s):
                    await self._arrived.wait()
            except TimeoutError:
                return None
        run_id = self._next()
        if run_id is None:
            return None
        if self._holder(run_id) is not None:
            return None  # a duplicate of a run another worker holds; that worker finishes it
        self.processing.append(run_id)
        token = self._new_token()
        self.leases[run_id] = (token, self._monotonic() + ttl_s)
        return Claim(run_id=run_id, token=token, lost=self.lost.get(run_id, 0))

    async def renew(self, claim: Claim, ttl_s: float) -> bool:
        if self._holder(claim.run_id) != claim.token:
            return False
        self.leases[claim.run_id] = (claim.token, self._monotonic() + ttl_s)
        return True

    async def complete(self, claim: Claim) -> bool:
        if not self._let_go(claim):
            return False
        self.lost.pop(claim.run_id, None)
        self._urgent_ids.discard(claim.run_id)
        return True

    def _let_go(self, claim: Claim) -> bool:
        if self._holder(claim.run_id) != claim.token:
            return False
        del self.leases[claim.run_id]
        self.processing.remove(claim.run_id)
        return True

    async def release(self, claim: Claim) -> bool:
        if not self._let_go(claim):
            return False
        self._line(claim.run_id).appendleft(claim.run_id)
        self._arrived.set()
        return True

    async def recover(self) -> list[UUID]:
        expired = [run_id for run_id in self.processing if self._holder(run_id) is None]
        for run_id in expired:
            self.processing.remove(run_id)
            self.leases.pop(run_id, None)
            self.lost[run_id] = self.lost.get(run_id, 0) + 1
            self._line(run_id).append(run_id)
        if expired:
            self._arrived.set()
        return expired

    async def waiting(self) -> int:
        return len(self.urgent) + len(self.pending)

    def _holder(self, run_id: UUID) -> str | None:
        """Token of the live lease on a run, or None when there is none or it expired."""
        lease = self.leases.get(run_id)
        if lease is None or lease[1] <= self._monotonic():
            return None
        return lease[0]


class InMemoryIdempotencyStore:
    """IdempotencyStore for tests and single-process runs. Keys expire by ``monotonic``."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._values: dict[str, tuple[str, float]] = {}
        self._monotonic = monotonic

    async def remember(self, key: str, value: str, ttl_s: float) -> str | None:
        now = self._monotonic()
        held = self._values.get(key)
        if held is not None and held[1] > now:
            return held[0]
        self._values[key] = (value, now + ttl_s)
        return None

    async def forget(self, key: str, value: str) -> None:
        held = self._values.get(key)
        if held is not None and held[0] == value:
            del self._values[key]


class InMemoryFlagStore:
    """FlagStore for tests."""

    def __init__(self) -> None:
        self.flags: dict[Flag, bool] = {}

    async def read(self) -> Mapping[Flag, bool]:
        return dict(self.flags)

    async def write(self, flag: Flag, on: bool | None) -> None:
        if on is None:
            self.flags.pop(flag, None)
        else:
            self.flags[flag] = on


class InMemoryAccountStore:
    """AccountStore for tests."""

    def __init__(self) -> None:
        self.accounts: dict[UUID, Account] = {}
        self.sessions: dict[str, tuple[UUID, datetime]] = {}
        self.opened: dict[str, Device] = {}
        self.history: dict[UUID, list[StartedRun]] = {}
        self.hidden: set[UUID] = set()

    async def open_session(
        self,
        account: Account,
        token_hash: str,
        *,
        opened_at: datetime,
        expires_at: datetime,
        device: str = "",
    ) -> None:
        known = self.accounts.get(account.id, account)
        self.accounts[account.id] = account.model_copy(update={"plan": known.plan})
        self.sessions[token_hash] = (account.id, expires_at)
        self.opened[token_hash] = Device(
            id=uuid4(), name=device, opened_at=opened_at, last_seen_at=opened_at
        )

    async def session_account(self, token_hash: str, now: datetime) -> Account | None:
        held = self.sessions.get(token_hash)
        if held is None or held[1] <= now:
            return None
        seen = {"last_seen_at": now}
        self.opened[token_hash] = self.opened[token_hash].model_copy(update=seen)
        return self.accounts[held[0]]

    async def devices(self, account_id: UUID, token_hash: str, now: datetime) -> list[Device]:
        found = [
            self.opened[token].model_copy(update={"current": token == token_hash})
            for token, (owner, expires_at) in self.sessions.items()
            if owner == account_id and expires_at > now
        ]
        return sorted(found, key=lambda device: device.last_seen_at, reverse=True)

    async def close_device(self, account_id: UUID, device_id: UUID) -> bool:
        for token, (owner, _) in self.sessions.items():
            if owner == account_id and self.opened[token].id == device_id:
                del self.sessions[token]
                return True
        return False

    async def close_other_sessions(self, account_id: UUID, token_hash: str) -> None:
        self.sessions = {
            t: s for t, s in self.sessions.items() if s[0] != account_id or t == token_hash
        }

    async def close_session(self, token_hash: str) -> None:
        self.sessions.pop(token_hash, None)

    async def set_two_factor(self, account_id: UUID, on: bool) -> None:
        account = self.accounts[account_id]
        self.accounts[account_id] = account.model_copy(update={"two_factor": on})

    async def close_sessions_of(self, email: str) -> None:
        people = {a.id for a in self.accounts.values() if a.email == email}
        self.sessions = {t: s for t, s in self.sessions.items() if s[0] not in people}

    async def add_run(self, account_id: UUID, run: StartedRun) -> None:
        self.history.setdefault(account_id, []).append(run)

    async def runs(
        self, account_id: UUID, limit: int, before: Mark | None = None, preset: str | None = None
    ) -> list[StartedRun]:
        held = sorted(
            self.history.get(account_id, []), key=lambda r: (r.started_at, r.run_id), reverse=True
        )
        return [
            r
            for r in held
            if r.run_id not in self.hidden
            and (before is None or (r.started_at, r.run_id) < before)
            and preset in (None, r.preset)
        ][:limit]

    async def has_run(self, account_id: UUID, run_id: UUID) -> bool:
        return any(run.run_id == run_id for run in self.history.get(account_id, []))

    async def count_runs(self, account_id: UUID, preset: str, since: datetime) -> int:
        held = self.history.get(account_id, [])
        return sum(run.preset == preset and run.started_at >= since for run in held)

    async def hide_runs(
        self, account_id: UUID, run_ids: Collection[UUID], at: datetime | None
    ) -> bool:
        known = {run.run_id for run in self.history.get(account_id, [])}.intersection(run_ids)
        self.hidden = self.hidden - known if at is None else self.hidden | known
        return bool(known)

    async def delete(self, account_id: UUID) -> None:
        self.accounts.pop(account_id, None)
        self.history.pop(account_id, None)
        self.sessions = {t: s for t, s in self.sessions.items() if s[0] != account_id}
