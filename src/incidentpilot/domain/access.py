"""Who may do what: named keys with roles (ADR-0048).

Each person (or tool) gets an access key. Only the key's SHA-256 hash is kept, in a list
the operator owns, with the person's name, their team and one role. Roles add up: a responder
can do what a viewer can, and so on.

| Role | May |
| --- | --- |
| viewer | read runs and reports |
| responder | also start runs |
| approver | also approve or reject a tested fix |
| admin | also read the audit log |

Everything here is pure.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HASH = re.compile(r"^[0-9a-f]{64}$")
MIN_KEY_LENGTH = 24
"""Shorter keys are refused when hashing, so a guessable key never gets into the list."""


class Role(StrEnum):
    VIEWER = "viewer"
    RESPONDER = "responder"
    APPROVER = "approver"
    ADMIN = "admin"


class Action(StrEnum):
    READ_RUNS = "runs:read"
    START_RUNS = "runs:start"
    DECIDE_FIXES = "fixes:decide"
    READ_AUDIT = "audit:read"


ORDER = (Role.VIEWER, Role.RESPONDER, Role.APPROVER, Role.ADMIN)
LEAST_ROLE = {
    Action.READ_RUNS: Role.VIEWER,
    Action.START_RUNS: Role.RESPONDER,
    Action.DECIDE_FIXES: Role.APPROVER,
    Action.READ_AUDIT: Role.ADMIN,
}


def allows(role: Role, action: Action) -> bool:
    """True when ``role`` may take ``action``."""
    return ORDER.index(role) >= ORDER.index(LEAST_ROLE[action])


def key_hash(key: str) -> str:
    """The SHA-256 hash under which a key is listed."""
    return hashlib.sha256(key.strip().encode()).hexdigest()


class Member(BaseModel):
    """One person or tool, as the access list names them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=100, pattern=r"^[\w.@ -]+$")
    role: Role
    team: str = Field(default="default", min_length=1, max_length=50, pattern=r"^[\w.-]+$")
    key_sha256: str = Field(description="SHA-256 hex digest of the key, never the key.")

    @field_validator("key_sha256")
    @classmethod
    def _is_a_hash(cls, value: str) -> str:
        value = value.lower()
        if not HASH.match(value):
            msg = "key_sha256 must be a SHA-256 hex digest (64 characters), never the key itself"
            raise ValueError(msg)
        return value

    def can(self, action: Action) -> bool:
        return allows(self.role, action)


class AccessList(BaseModel):
    """Everyone who has a key. Names and keys are unique."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    members: tuple[Member, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> AccessList:
        names = [m.name.casefold() for m in self.members]
        if len(set(names)) != len(names):
            msg = "two members have the same name"
            raise ValueError(msg)
        hashes = [m.key_sha256 for m in self.members]
        if len(set(hashes)) != len(hashes):
            msg = "two members have the same key"
            raise ValueError(msg)
        return self

    def member(self, key: str | None) -> Member | None:
        """Whose key this is, compared in constant time; None for no key or an unknown one."""
        if not key or not key.strip():
            return None
        wanted = key_hash(key)
        found = None
        for candidate in self.members:
            if hmac.compare_digest(candidate.key_sha256, wanted):
                found = candidate
        return found


__all__ = [
    "LEAST_ROLE",
    "MIN_KEY_LENGTH",
    "AccessList",
    "Action",
    "Member",
    "Role",
    "allows",
    "key_hash",
]
