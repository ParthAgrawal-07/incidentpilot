"""Token buckets: waiting for capacity, refilling, fairness, and per-model limits."""

import asyncio

import pytest

from incidentpilot.adapters.rate_limit import ModelRateLimiter, RateLimits, TokenBucket
from tests.support.llm import SleepClock


def bucket(clock: SleepClock, capacity: float = 10, rate: float = 1) -> TokenBucket:
    return TokenBucket(capacity, rate, monotonic=clock.monotonic, sleep=clock.sleep)


@pytest.mark.parametrize(("capacity", "rate"), [(0, 1), (-1, 1), (1, 0), (1, -1)])
def test_bucket_needs_positive_capacity_and_rate(capacity: float, rate: float) -> None:
    with pytest.raises(ValueError, match=r"^the bucket must"):
        TokenBucket(capacity, rate)


async def test_a_full_bucket_gives_at_once() -> None:
    clock = SleepClock()
    b = bucket(clock)

    waited = await b.acquire(10)

    assert waited == 0
    assert clock.sleeps == []
    assert b.level == 0


async def test_an_empty_bucket_waits_exactly_for_the_shortfall() -> None:
    clock = SleepClock()
    b = bucket(clock, capacity=10, rate=2)
    await b.acquire(10)

    waited = await b.acquire(3)

    assert waited == pytest.approx(1.5)
    assert clock.sleeps == [pytest.approx(1.5)]


async def test_the_bucket_refills_with_time_but_never_past_capacity() -> None:
    clock = SleepClock()
    b = bucket(clock, capacity=10, rate=1)
    await b.acquire(10)

    clock.now += 4
    assert b.level == pytest.approx(4)
    clock.now += 100
    assert b.level == pytest.approx(10)


async def test_taking_more_than_the_bucket_holds_is_refused() -> None:
    b = bucket(SleepClock(), capacity=5)

    with pytest.raises(ValueError, match=r"^cannot take 6 units from a bucket that holds 5$"):
        await b.acquire(6)


@pytest.mark.parametrize("amount", [0, -3])
async def test_taking_nothing_never_waits(amount: float) -> None:
    clock = SleepClock()
    b = bucket(clock)
    await b.acquire(10)

    assert await b.acquire(amount) == 0
    assert clock.sleeps == []


async def test_draining_empties_the_bucket() -> None:
    clock = SleepClock()
    b = bucket(clock, capacity=10, rate=5)

    b.drain()

    assert b.level == 0
    assert await b.acquire(5) == pytest.approx(1)


def test_per_minute_spreads_the_limit_over_sixty_seconds() -> None:
    b = TokenBucket.per_minute(30)

    assert b.capacity == 30
    assert b.refill_per_s == pytest.approx(0.5)


async def test_waiters_are_served_in_arrival_order() -> None:
    clock = SleepClock()
    b = bucket(clock, capacity=10, rate=1)
    await b.acquire(10)
    order: list[str] = []

    async def take(name: str, amount: float) -> None:
        await b.acquire(amount)
        order.append(name)

    await asyncio.gather(take("big", 8), take("small", 1))

    assert order == ["big", "small"]


async def test_model_limiter_takes_one_request_and_the_tokens() -> None:
    clock = SleepClock()
    limiter = ModelRateLimiter(
        {"m": RateLimits(requests_per_minute=2, tokens_per_minute=600)},
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert await limiter.acquire("m", 300) == 0
    assert await limiter.acquire("m", 300) == 0
    waited = await limiter.acquire("m", 10)

    # A request slot frees up every 30 s; the tokens refill meanwhile, so no extra wait.
    assert waited == pytest.approx(30)


async def test_model_limiter_caps_a_huge_request_at_the_per_minute_limit() -> None:
    clock = SleepClock()
    limiter = ModelRateLimiter(
        {"m": RateLimits(requests_per_minute=100, tokens_per_minute=600)},
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert await limiter.acquire("m", 10_000) == 0
    assert await limiter.acquire("m", 60) == pytest.approx(6)


async def test_models_without_limits_are_not_throttled() -> None:
    limiter = ModelRateLimiter({})

    assert await limiter.acquire("unknown", 10**9) == 0
    limiter.penalise("unknown")  # no error


async def test_penalising_a_model_makes_its_next_call_wait() -> None:
    clock = SleepClock()
    limiter = ModelRateLimiter(
        {"m": RateLimits(requests_per_minute=60, tokens_per_minute=6000)},
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    limiter.penalise("m")

    # One request slot refills in 1 s, and 100 tokens refill in that same second.
    assert await limiter.acquire("m", 100) == pytest.approx(1)


async def test_tokens_can_be_the_slower_limit() -> None:
    clock = SleepClock()
    limiter = ModelRateLimiter(
        {"m": RateLimits(requests_per_minute=60, tokens_per_minute=60)},
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )
    await limiter.acquire("m", 60)

    assert await limiter.acquire("m", 30) == pytest.approx(1 + 29)


@pytest.mark.timeout(5)
async def test_a_rounding_sized_shortfall_does_not_wait_forever() -> None:
    # At a large clock value, a 1e-12 s sleep does not move the clock at all, so a bucket
    # that waited for float dust would loop forever. Hypothesis found this.
    clock = SleepClock()
    clock.now = 1e12
    b = bucket(clock, capacity=1, rate=1)
    await b.acquire(1e-12)

    assert await b.acquire(1) == 0
    assert b.level == 0
