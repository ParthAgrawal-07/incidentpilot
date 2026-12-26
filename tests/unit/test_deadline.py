"""Every request has a time limit (ADR-0052), except the ones that must not be cut off."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import httpx
import pytest

from incidentpilot.api import create_app
from incidentpilot.api.deadline import DeadlineMiddleware, has_deadline
from incidentpilot.domain.run import Run
from tests.unit import test_api


async def test_a_request_that_hangs_is_answered_with_504_and_may_be_retried() -> None:
    env = test_api.Env()
    real = env.store.save_run

    async def hangs(run: Run) -> None:
        await asyncio.Event().wait()

    env.store.save_run = hangs  # type: ignore[method-assign]
    app = create_app(env.service, request_timeout_s=0.05)
    headers = test_api.key()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        slow = await client.post("/v1/runs", json={"alert": test_api.ALERT}, headers=headers)
        env.store.save_run = real  # type: ignore[method-assign]
        again = await client.post("/v1/runs", json={"alert": test_api.ALERT}, headers=headers)

    test_api.assert_problem(slow, 504, "request-timeout")
    assert again.status_code == 202


@pytest.mark.parametrize(
    ("path", "limited"),
    [
        ("/healthz", True),
        ("/v1/runs", True),
        (f"/v1/runs/{uuid4()}", True),
        (f"/v1/runs/{uuid4()}/report", True),
        ("/v1/webhooks/alertmanager", True),
        (f"/v1/runs/{uuid4()}/events", False),
        (f"/v1/runs/{uuid4()}/approve", False),
        (f"/v1/runs/{uuid4()}/reject", False),
        ("/v1/account/delete", False),
    ],
)
def test_which_requests_have_a_deadline(path: str, limited: bool) -> None:
    assert has_deadline(path) is limited


async def test_a_timeout_that_is_not_the_deadline_is_not_hidden() -> None:
    async def app(*_: object) -> None:
        raise TimeoutError("the database")

    async def nothing(*_: object) -> dict[str, object]:
        return {}

    scope = {"type": "http", "path": "/v1/runs", "method": "GET"}
    with pytest.raises(TimeoutError, match="the database"):
        await DeadlineMiddleware(app, 1.0)(scope, nothing, nothing)  # type: ignore[arg-type]
