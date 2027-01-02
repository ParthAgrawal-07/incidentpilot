"""RedisRunKeyStore: visitors' API keys, encrypted, in Redis (ADR-0037)."""

from __future__ import annotations

from uuid import UUID

from pydantic import SecretStr
from redis.asyncio import Redis

from incidentpilot.adapters.redis_sealed import GoneError, SealedRecords
from incidentpilot.domain.ports.run_keys import RunKeyGoneError


class RedisRunKeyStore:
    def __init__(
        self,
        redis: Redis,
        secret: SecretStr,
        *,
        ttl_s: int = 3600,
        prefix: str = "incidentpilot:runkey",
    ) -> None:
        self._records = SealedRecords(
            redis, secret, purpose="incidentpilot run keys v1", prefix=prefix, ttl_s=ttl_s
        )

    async def put(self, run_id: UUID, key: SecretStr) -> None:
        await self._records.put(run_id, key.get_secret_value().encode())

    async def get(self, run_id: UUID) -> SecretStr | None:
        try:
            held = await self._records.get(run_id)
        except GoneError:
            raise RunKeyGoneError(run_id) from None
        return None if held is None else SecretStr(held.decode())

    async def forget(self, run_id: UUID) -> None:
        await self._records.forget(run_id)
