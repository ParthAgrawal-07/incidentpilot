"""A worker process for the crash test: ``python -m tests.integration.crash_worker``.

Reads INCIDENTPILOT_DATABASE_URL, INCIDENTPILOT_REDIS_URL and INCIDENTPILOT_LEASE_TTL_S, and
works until it is killed.
"""

import asyncio

from redis.asyncio import Redis

from incidentpilot.bootstrap import worker_runtime
from incidentpilot.config import Settings
from tests.integration.workers import counting_handlers


async def main() -> None:
    settings = Settings()
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    async with worker_runtime(counting_handlers(redis), settings) as worker:
        await worker.run_forever(asyncio.Event())


if __name__ == "__main__":
    asyncio.run(main())
