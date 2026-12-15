"""The in-memory StateStore and RunQueue pass the same contracts as Postgres and Redis."""

import pytest

from incidentpilot.adapters.memory import InMemoryRunQueue, InMemoryStateStore
from tests.support.contracts import Advance, RunQueueContract, StateStoreContract
from tests.support.orchestration import ManualMonotonic


class TestInMemoryStateStore(StateStoreContract):
    @pytest.fixture
    def store(self) -> InMemoryStateStore:
        return InMemoryStateStore()


class TestInMemoryRunQueue(RunQueueContract):
    @pytest.fixture
    def clock(self) -> ManualMonotonic:
        return ManualMonotonic()

    @pytest.fixture
    def queue(self, clock: ManualMonotonic) -> InMemoryRunQueue:
        return InMemoryRunQueue(monotonic=clock)

    @pytest.fixture
    def advance(self, clock: ManualMonotonic) -> Advance:
        async def move(seconds: float) -> None:
            clock.advance(seconds)

        return move
