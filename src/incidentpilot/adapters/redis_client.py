"""The Redis client every adapter uses, with limits on how long a call may take (ADR-0052)."""

from __future__ import annotations

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff

TIMEOUT_S = 5.0


def redis_client(url: str, *, blocks_for_s: float = 0.0, timeout_s: float = TIMEOUT_S) -> Redis:
    """A client whose calls fail after ``timeout_s`` instead of hanging.

    ``blocks_for_s`` is the longest a command may block on purpose (XREAD with BLOCK). It is
    added to the read timeout; without it a quiet blocking read looks like a dead server. A
    dropped connection is retried twice, quickly.
    """
    return Redis.from_url(
        url,
        socket_connect_timeout=timeout_s,
        socket_timeout=timeout_s + blocks_for_s,
        health_check_interval=30,
        retry=Retry(ExponentialBackoff(cap=0.5, base=0.05), 2),
    )
