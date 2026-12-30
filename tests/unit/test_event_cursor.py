"""Invalid caller-provided stream IDs must not turn into Redis command errors."""

from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from incidentpilot.adapters.redis_event_log import PREFIX, RedisRunEventLog


@pytest.mark.parametrize(
    "cursor",
    ["²", "9" * 5000, "18446744073709551616", "1-18446744073709551616", "1-", "1-٢"],
)
async def test_invalid_cursor_replays_the_log(cursor: str) -> None:
    redis = Mock(spec=Redis)
    redis.xread = AsyncMock(return_value=[])
    run_id = uuid4()
    assert await RedisRunEventLog(redis).read(run_id, cursor) == []
    redis.xread.assert_awaited_once_with({PREFIX + str(run_id): "0-0"}, count=500, block=None)


@pytest.mark.parametrize("cursor", ["1", "0-0", "18446744073709551615-18446744073709551615"])
async def test_valid_cursor_is_preserved(cursor: str) -> None:
    redis = Mock(spec=Redis)
    redis.xread = AsyncMock(return_value=[])
    run_id = uuid4()
    assert await RedisRunEventLog(redis).read(run_id, cursor, wait_s=0.0001) == []
    redis.xread.assert_awaited_once_with({PREFIX + str(run_id): cursor}, count=500, block=1)
