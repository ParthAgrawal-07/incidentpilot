"""A time limit for every request (ADR-0052): 504 instead of a connection that hangs."""

from __future__ import annotations

import asyncio
import logging
import re

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from incidentpilot.api.problems import TYPE_PREFIX, Problem, problem_response

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_S = 30.0
_NO_DEADLINE = re.compile(r"/v1/(runs/[^/]+/(events|approve|reject)|account/delete)")
"""The live event stream lasts as long as the run. Opening a change request and deleting an
account must not be cut off half done; their own calls have timeouts."""


def has_deadline(path: str) -> bool:
    return _NO_DEADLINE.fullmatch(path) is None


class DeadlineMiddleware:
    """Cancels a request that takes too long and says so, unless its answer already began."""

    def __init__(self, app: ASGIApp, timeout_s: float = REQUEST_TIMEOUT_S) -> None:
        self._app = app
        self._timeout_s = timeout_s

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not has_deadline(scope["path"]):
            await self._app(scope, receive, send)
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        limit = asyncio.timeout(self._timeout_s)
        try:
            async with limit:
                await self._app(scope, receive, watched)
        except TimeoutError:
            if not limit.expired() or started:
                raise
            logger.warning("%s %s took over %g s", scope["method"], scope["path"], self._timeout_s)
            problem = Problem(
                type=TYPE_PREFIX + "request-timeout",
                title="The request took too long",
                status=504,
                detail="try again; starting a run again is safe with the same Idempotency-Key",
            )
            await problem_response(Request(scope), problem)(scope, receive, send)
