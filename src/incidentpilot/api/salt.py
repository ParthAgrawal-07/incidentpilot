"""A salt shared by every API process, new each day (ADR-0049).

Visitors' addresses and e-mail addresses are only ever counted as salted hashes. A salt made
in each process gave each API replica its own counters, so two replicas let a visitor through
twice as often. The salt now lives in the shared store, so every replica hashes alike, and it
is replaced every UTC day, so an old hash cannot be matched to anyone.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime

from incidentpilot.domain.ports.idempotency import IdempotencyStore

SALT_TTL_S = 2 * 24 * 3600.0
"""Kept a little over a day, so a request just after midnight still finds yesterday's."""


async def shared_salt(store: IdempotencyStore, name: str, now: datetime) -> bytes:
    """Today's salt for ``name``: the first process to ask makes it, the rest read it."""
    fresh = secrets.token_hex(32)
    kept = await store.remember(f"salt:{name}:{now.date().isoformat()}", fresh, SALT_TTL_S)
    return bytes.fromhex(kept or fresh)


async def salted(store: IdempotencyStore, name: str, now: datetime, value: str) -> str:
    """The value hashed with today's shared salt (32 hex characters)."""
    salt = await shared_salt(store, name, now)
    return hmac.new(salt, value.encode(), hashlib.sha256).hexdigest()[:32]
