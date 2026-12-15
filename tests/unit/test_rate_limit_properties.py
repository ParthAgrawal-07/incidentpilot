"""Property-based tests (Hypothesis): a token bucket never lets through more than it should."""

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.adapters.rate_limit import TokenBucket
from tests.support.llm import SleepClock

pytestmark = pytest.mark.property


@given(
    capacity=st.integers(1, 100),
    rate=st.floats(0.1, 50),
    amounts=st.lists(st.floats(0.01, 1), min_size=1, max_size=40),
    gaps=st.lists(st.floats(0, 5), min_size=40, max_size=40),
)
def test_units_taken_never_exceed_capacity_plus_refill(
    capacity: int, rate: float, amounts: list[float], gaps: list[float]
) -> None:
    clock = SleepClock()
    bucket = TokenBucket(capacity, rate, monotonic=clock.monotonic, sleep=clock.sleep)
    start = clock.now

    async def run() -> float:
        taken = 0.0
        for fraction, gap in zip(amounts, gaps, strict=False):
            clock.now += gap
            amount = fraction * capacity
            await bucket.acquire(amount)
            taken += amount
        return taken

    taken = asyncio.run(run())

    assert taken <= capacity + rate * (clock.now - start) + 1e-6


@given(capacity=st.integers(1, 100), rate=st.floats(0.1, 50), amount=st.floats(0.01, 1))
def test_level_stays_between_zero_and_capacity(capacity: int, rate: float, amount: float) -> None:
    clock = SleepClock()
    bucket = TokenBucket(capacity, rate, monotonic=clock.monotonic, sleep=clock.sleep)

    for _ in range(3):
        asyncio.run(bucket.acquire(amount * capacity))
        assert 0 <= bucket.level <= capacity
