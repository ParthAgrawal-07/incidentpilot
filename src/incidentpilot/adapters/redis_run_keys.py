"""RedisRunKeyStore: visitors' API keys, encrypted, in Redis (ADR-0037).

Redis writes snapshots to disk, so a key is encrypted before it gets there. The encryption key
is derived from a secret that the API and the workers share in their environment.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from redis.asyncio import Redis

from incidentpilot.domain.ports.run_keys import RunKeyGoneError

MARKER_TTL_S = 7 * 24 * 3600
"""How long a run is remembered as one with its own key; far longer than any run lasts."""


class RedisRunKeyStore:
    def __init__(
        self,
        redis: Redis,
        secret: SecretStr,
        *,
        ttl_s: int = 3600,
        prefix: str = "incidentpilot:runkey",
    ) -> None:
        if not secret.get_secret_value():
            msg = "run keys need a secret to encrypt them with"
            raise ValueError(msg)
        derived = hmac.new(
            secret.get_secret_value().encode(), b"incidentpilot run keys v1", hashlib.sha256
        ).digest()
        self._cipher = Fernet(base64.urlsafe_b64encode(derived))
        self._redis = redis
        self._ttl_s = ttl_s
        self._prefix = prefix

    def _names(self, run_id: UUID) -> tuple[str, str]:
        return f"{self._prefix}:{run_id}", f"{self._prefix}:{run_id}:own"

    async def put(self, run_id: UUID, key: SecretStr) -> None:
        name, marker = self._names(run_id)
        await self._redis.set(marker, "1", ex=MARKER_TTL_S)
        await self._redis.set(
            name, self._cipher.encrypt(key.get_secret_value().encode()), ex=self._ttl_s
        )

    async def get(self, run_id: UUID) -> SecretStr | None:
        name, marker = self._names(run_id)
        held, own = await self._redis.mget(name, marker)
        if own is None:
            return None
        if held is None:
            raise RunKeyGoneError(run_id)
        try:
            return SecretStr(self._cipher.decrypt(held).decode())
        except InvalidToken:
            raise RunKeyGoneError(run_id) from None

    async def forget(self, run_id: UUID) -> None:
        await self._redis.delete(self._names(run_id)[0])
