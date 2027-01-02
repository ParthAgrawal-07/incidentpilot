"""RedisRunMaterialStore: the logs and metrics people give us, encrypted, in Redis (ADR-0072).

Redis here is not backed up, so what is deleted is gone. The text is packed first: logs shrink to
about a tenth, and this Redis is small.
"""

from __future__ import annotations

import zlib
from uuid import UUID

from pydantic import SecretStr
from redis.asyncio import Redis

from incidentpilot.adapters.redis_sealed import GoneError, SealedRecords
from incidentpilot.domain.material import Material
from incidentpilot.domain.ports.run_material import RunMaterialGoneError


class RedisRunMaterialStore:
    def __init__(
        self,
        redis: Redis,
        secret: SecretStr,
        *,
        ttl_s: int = 3600,
        prefix: str = "incidentpilot:material",
    ) -> None:
        self._records = SealedRecords(
            redis, secret, purpose="incidentpilot run material v1", prefix=prefix, ttl_s=ttl_s
        )

    async def put(self, run_id: UUID, material: Material) -> None:
        await self._records.put(run_id, zlib.compress(material.model_dump_json().encode()))

    async def get(self, run_id: UUID) -> Material | None:
        try:
            held = await self._records.get(run_id)
        except GoneError:
            raise RunMaterialGoneError(run_id) from None
        return None if held is None else Material.model_validate_json(zlib.decompress(held))

    async def forget(self, run_id: UUID) -> None:
        await self._records.forget(run_id)
