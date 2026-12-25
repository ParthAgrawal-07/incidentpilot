"""Request limits for every ``/v1`` route (ADR-0050).

Three groups, each counted per caller and minute: reads, writes and Alertmanager's webhook. They
stop one caller from keeping the API busy. The demo and sign-in keep their own, much stricter
limits, which protect the model quota and passwords.

Who the caller is: the public proxy (Caddyfile) says in ``X-Demo-Visitor`` which address Vercel
saw. Someone who calls the proxy directly can make that up, so the address that really connected
(``X-Peer-Address``) is counted too, with a higher limit, since many visitors share Vercel's
addresses. Only salted hashes of addresses are kept, as for the demo (ADR-0049).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from incidentpilot.api.problems import TYPE_PREFIX, Problem, problem_response
from incidentpilot.api.salt import shared_salt
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.idempotency import IdempotencyStore
from incidentpilot.domain.ports.request_counter import RequestCounter

logger = logging.getLogger(__name__)

VISITOR = "X-Demo-Visitor"
PEER = "X-Peer-Address"
WEBHOOK_PATH = "/v1/webhooks/alertmanager"
WINDOW_S = 60.0
PEER_FACTOR = 10
"""How many visitors' worth of requests one connecting address may send."""
STORE_TIMEOUT_S = 0.5
MAX_ADDRESS = 255


class Group(StrEnum):
    READ = "read"
    WRITE = "write"
    WEBHOOK = "webhook"


def group_of(method: str, path: str) -> Group | None:
    """Which limit a request falls under; None for what is not limited (health, the run page)."""
    if not path.startswith("/v1/"):
        return None
    if path == WEBHOOK_PATH:
        return Group.WEBHOOK
    return Group.READ if method in ("GET", "HEAD", "OPTIONS") else Group.WRITE


@dataclass(frozen=True)
class Caller:
    visitor: str
    peer: str


def caller_of(scope: Scope) -> Caller:
    headers = Headers(scope=scope)
    client = scope.get("client")
    peer = headers.get(PEER, "").strip() or (client[0] if client else "unknown")
    visitor = headers.get(VISITOR, "").strip() or peer
    return Caller(visitor[:MAX_ADDRESS], peer[:MAX_ADDRESS])


class ApiLimits:
    """Decides whether a caller may send one more request in this minute."""

    def __init__(
        self,
        counter: RequestCounter,
        salts: IdempotencyStore,
        clock: Clock,
        per_minute: Mapping[Group, int],
    ) -> None:
        self._counter = counter
        self._salts = salts
        self._clock = clock
        self._per_minute = per_minute
        self._salt: tuple[date, bytes] | None = None

    async def retry_after(self, group: Group, caller: Caller) -> int | None:
        """Seconds to wait when the caller is over a limit, else None.

        A counter that fails or hangs lets the request through: a broken limit must not take
        the API down with it."""
        limit = self._per_minute.get(group, 0)
        if limit <= 0:
            return None
        try:
            async with asyncio.timeout(STORE_TIMEOUT_S):
                over = await self._over(f"{group}:visitor", caller.visitor, limit)
                if over is None and caller.peer != caller.visitor:
                    over = await self._over(f"{group}:peer", caller.peer, limit * PEER_FACTOR)
                return over
        except Exception as exc:
            logger.warning("request limits skipped: %s", type(exc).__name__)
            return None

    async def _over(self, kind: str, address: str, limit: int) -> int | None:
        count = await self._counter.hit(f"{kind}:{await self._hash(address)}", WINDOW_S)
        return max(1, math.ceil(count.resets_in_s)) if count.seen > limit else None

    async def _hash(self, address: str) -> str:
        now = self._clock.now()
        if self._salt is None or self._salt[0] != now.date():
            self._salt = now.date(), await shared_salt(self._salts, "api", now)
        return hmac.new(self._salt[1], address.encode(), hashlib.sha256).hexdigest()[:32]


class RateLimitMiddleware:
    """Answers 429 before any route runs. Reads ``app.state.limits``; None limits nothing."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        wait = await self._wait(scope) if scope["type"] == "http" else None
        if wait is None:
            await self._app(scope, receive, send)
            return
        problem = Problem(
            type=TYPE_PREFIX + "too-many-requests",
            title="Too many requests",
            status=429,
            detail=f"try again in {wait} s",
        )
        response = problem_response(Request(scope), problem, {"Retry-After": str(wait)})
        await response(scope, receive, send)

    async def _wait(self, scope: Scope) -> int | None:
        limits: ApiLimits | None = getattr(scope["app"].state, "limits", None)
        group = group_of(scope["method"], scope["path"])
        if limits is None or group is None:
            return None
        return await limits.retry_after(group, caller_of(scope))
