"""SealedRecords: short-lived secrets by run, encrypted, in Redis (ADR-0037, ADR-0072).

Redis writes snapshots to disk, so a value is encrypted before it gets there. The encryption key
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

MARKER_TTL_S = 7 * 24 * 3600
"""How long a run is remembered as one that had a value; far longer than any run lasts."""


class GoneError(Exception):
    """There was a value, and it was deleted, has expired or cannot be read any more."""


class SealedRecords:
    """One kind of value. ``purpose`` keeps the kinds from reading each other's."""

    def __init__(
        self, redis: Redis, secret: SecretStr, *, purpose: str, prefix: str, ttl_s: int
    ) -> None:
        if not secret.get_secret_value():
            msg = f"{purpose} need a secret to encrypt them with"
            raise ValueError(msg)
        derived = hmac.new(
            secret.get_secret_value().encode(), purpose.encode(), hashlib.sha256
        ).digest()
        self._cipher = Fernet(base64.urlsafe_b64encode(derived))
        self._redis = redis
        self._ttl_s = ttl_s
        self._prefix = prefix

    def _names(self, run_id: UUID) -> tuple[str, str]:
        return f"{self._prefix}:{run_id}", f"{self._prefix}:{run_id}:own"

    async def put(self, run_id: UUID, value: bytes) -> None:
        name, marker = self._names(run_id)
        await self._redis.set(marker, "1", ex=MARKER_TTL_S)
        await self._redis.set(name, self._cipher.encrypt(value), ex=self._ttl_s)

    async def get(self, run_id: UUID) -> bytes | None:
        """The value, or None when the run never had one. Raises GoneError when it did."""
        name, marker = self._names(run_id)
        held, own = await self._redis.mget(name, marker)
        if own is None:
            return None
        if held is None:
            raise GoneError
        try:
            return self._cipher.decrypt(held)
        except InvalidToken:
            raise GoneError from None

    async def forget(self, run_id: UUID) -> None:
        await self._redis.delete(self._names(run_id)[0])
