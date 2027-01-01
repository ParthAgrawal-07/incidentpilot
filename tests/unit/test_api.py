"""The HTTP API: runs, reports, the Alertmanager webhook, and problem-details errors."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.memory import (
    InMemoryIdempotencyStore,
    InMemoryRunQueue,
    InMemoryStateStore,
)
from incidentpilot.api import RunService, create_app
from incidentpilot.api.problems import PROBLEM_JSON
from incidentpilot.api.webhook import SIGNATURE_HEADER, sign
from incidentpilot.domain.budget import Budget
from incidentpilot.domain.models import Alert
from incidentpilot.domain.run import Run, RunStatus

NOW = datetime(2026, 12, 15, 20, 5, tzinfo=UTC)
SECRET = SecretStr("webhook-test-secret-0123456789")
ALERT: dict[str, Any] = {
    "name": "HighErrorRate",
    "service": "payments",
    "severity": "critical",
    "summary": "5xx above 5%",
    "starts_at": "2026-12-15T20:00:00Z",
}


class Clock:
    def now(self) -> datetime:
        return NOW


class Env:
    def __init__(self) -> None:
        self.store = InMemoryStateStore()
        self.queue = InMemoryRunQueue()
        self.idem = InMemoryIdempotencyStore()
        self.service = RunService(
            self.store,
            self.queue,
            self.idem,
            Clock(),
            default_budget=Budget(max_steps=10),
        )


@pytest.fixture
def env() -> Env:
    return Env()


@pytest.fixture
async def client(env: Env) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(env.service, webhook_secret=SECRET)
    # Starlette re-raises after answering 500; the test checks the answer, not the raise.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid4().hex}


def assert_problem(response: httpx.Response, status: int, slug: str | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["status"] == status
    assert body["title"]
    assert body["instance"] == response.request.url.path
    if slug is not None:
        assert body["type"] == f"urn:incidentpilot:problem:{slug}"


# ---- POST /v1/runs -------------------------------------------------------------------------


async def test_a_new_run_is_saved_and_queued_to_be_planned(
    env: Env, client: httpx.AsyncClient
) -> None:
    response = await client.post("/v1/runs", json={"alert": ALERT}, headers=key())

    assert response.status_code == 202
    body = response.json()
    assert response.headers["location"] == f"/v1/runs/{body['id']}"
    assert body["status"] == "pending"
    assert body["prompts"] == []  # no model was called yet
    assert body["budget"]["max_steps"] == 10
    assert [(s["id"], s["action"]) for s in body["steps"]] == [("plan", "planner")]
    assert list(env.queue.urgent) == list(env.store.runs) == [UUID(body["id"])]


async def test_the_same_key_returns_the_same_run_and_queues_it_once(
    env: Env, client: httpx.AsyncClient
) -> None:
    headers = key()
    first = await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)
    again = await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)

    assert again.status_code == 200
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    assert await env.queue.waiting() == 1


async def test_a_key_reused_for_another_request_is_refused(client: httpx.AsyncClient) -> None:
    headers = key()
    await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)
    other = await client.post(
        "/v1/runs", json={"alert": {**ALERT, "service": "orders"}}, headers=headers
    )

    assert_problem(other, 422, "idempotency-key-reused")


async def test_a_request_budget_overrides_the_default(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/v1/runs", json={"alert": ALERT, "budget": {"max_tokens": 500}}, headers=key()
    )

    assert response.json()["budget"]["max_tokens"] == 500
    assert response.json()["budget"]["max_steps"] is None


@pytest.mark.parametrize("value", [None, "", "   ", "k" * 256])
async def test_a_missing_or_bad_key_is_refused(
    value: str | None, client: httpx.AsyncClient
) -> None:
    headers = {} if value is None else {"Idempotency-Key": value}

    response = await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)

    assert_problem(response, 400, "idempotency-key-required")


async def test_an_invalid_body_lists_the_fields(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/v1/runs", json={"alert": {**ALERT, "severity": "huge"}}, headers=key()
    )

    assert_problem(response, 422, "invalid-request")
    assert response.json()["errors"][0]["loc"] == ["body", "alert", "severity"]


async def test_a_request_still_being_saved_answers_409(env: Env, client: httpx.AsyncClient) -> None:
    saving, release = asyncio.Event(), asyncio.Event()

    async def slow(run: Run) -> None:
        saving.set()
        await release.wait()

    env.store.save_run = slow  # type: ignore[method-assign]
    headers = key()
    first = asyncio.create_task(client.post("/v1/runs", json={"alert": ALERT}, headers=headers))
    await saving.wait()

    second = await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)

    assert_problem(second, 409, "request-in-progress")
    assert second.headers["retry-after"] == "1"
    first.cancel()


async def test_a_failed_request_frees_its_key(env: Env, client: httpx.AsyncClient) -> None:
    calls = 0
    real = env.store.save_run

    async def flaky(run: Run) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("store crashed")
        await real(run)

    env.store.save_run = flaky  # type: ignore[method-assign]
    headers = key()

    failed = await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)
    retried = await client.post("/v1/runs", json={"alert": ALERT}, headers=headers)

    assert_problem(failed, 500)
    assert "store crashed" not in failed.text
    assert retried.status_code == 202


# ---- GET /v1/runs/{id} and the report ------------------------------------------------------


async def test_a_run_can_be_read_back(client: httpx.AsyncClient) -> None:
    created = (await client.post("/v1/runs", json={"alert": ALERT}, headers=key())).json()

    response = await client.get(f"/v1/runs/{created['id']}")

    assert response.status_code == 200
    assert response.json() == created
    assert created["trace_id"] == UUID(created["id"]).hex


@pytest.mark.parametrize(
    "path", ["/v1/runs/{id}", "/v1/runs/{id}/report", "/v1/runs/{id}/report.md"]
)
async def test_an_unknown_run_is_404(path: str, client: httpx.AsyncClient) -> None:
    response = await client.get(path.format(id=uuid4()))

    assert_problem(response, 404, "run-not-found")


async def test_a_bad_run_id_is_422(client: httpx.AsyncClient) -> None:
    assert_problem(await client.get("/v1/runs/not-a-uuid"), 422, "invalid-request")


async def test_the_report_of_a_queued_run_is_not_complete(client: httpx.AsyncClient) -> None:
    created = (await client.post("/v1/runs", json={"alert": ALERT}, headers=key())).json()

    report = (await client.get(f"/v1/runs/{created['id']}/report")).json()

    assert report["complete"] is False
    assert report["status"] == "pending"
    assert report["trace_id"] == created["trace_id"]
    assert report["alert"]["service"] == "payments"
    assert report["findings"] == []
    assert report["root_cause"] is None
    assert report["steps"][0]["service"] == "payments"
    assert report["evidence_quality"] == {
        "cited": 0,
        "supported": 0,
        "reviewed": False,
        "precision": None,
    }


async def test_the_markdown_report_of_a_queued_run_says_it_is_not_reviewed(
    client: httpx.AsyncClient,
) -> None:
    created = (await client.post("/v1/runs", json={"alert": ALERT}, headers=key())).json()

    response = await client.get(f"/v1/runs/{created['id']}/report.md")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.text == (
        "# Root cause report\n\n"
        f"Run {created['id']}: pending (trace {UUID(created['id']).hex}). "
        "The critic has not reviewed these findings yet.\n\n"
    )


# ---- the Alertmanager webhook --------------------------------------------------------------


def am_alert(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status": "firing",
        "labels": {"alertname": "HighErrorRate", "service": "payments", "severity": "critical"},
        "annotations": {"summary": "5xx above 5%"},
        "startsAt": "2026-12-15T20:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus/graph",
        "fingerprint": "abc123",
    }
    return {**base, **over}


def payload(*alerts: dict[str, Any]) -> bytes:
    return json.dumps(
        {
            "version": "4",
            "status": "firing",
            "receiver": "incidentpilot",
            "groupKey": '{}:{alertname="HighErrorRate"}',
            "truncatedAlerts": 0,
            "alerts": list(alerts) or [am_alert()],
        }
    ).encode()


BEARER = {"Authorization": f"Bearer {SECRET.get_secret_value()}"}


async def post_hook(
    client: httpx.AsyncClient, body: bytes, headers: dict[str, str] | None = None
) -> httpx.Response:
    return await client.post(
        "/v1/webhooks/alertmanager",
        content=body,
        headers={"content-type": "application/json", **(BEARER if headers is None else headers)},
    )


async def test_a_firing_alert_starts_a_run(env: Env, client: httpx.AsyncClient) -> None:
    response = await post_hook(client, payload())

    assert response.status_code == 202
    (outcome,) = response.json()["alerts"]
    assert outcome["fingerprint"] == "abc123"
    assert outcome["duplicate"] is False
    run = await env.store.load_run(UUID(outcome["run_id"]))
    assert run is not None
    assert run.status is RunStatus.PENDING
    alert = Alert.model_validate(run.graph.step("plan").inputs["alert"])
    assert alert.name == "HighErrorRate"


async def test_a_signed_body_is_accepted(client: httpx.AsyncClient) -> None:
    body = payload()

    response = await post_hook(client, body, {SIGNATURE_HEADER: sign(body, SECRET)})

    assert response.status_code == 202


async def test_the_same_alert_sent_again_starts_nothing_new(
    env: Env, client: httpx.AsyncClient
) -> None:
    first = (await post_hook(client, payload())).json()["alerts"][0]
    again = (await post_hook(client, payload())).json()["alerts"][0]

    assert again == {**first, "duplicate": True}
    assert await env.queue.waiting() == 1


async def test_redelivery_with_changed_annotations_does_not_fail_the_group(
    env: Env, client: httpx.AsyncClient
) -> None:
    first = (await post_hook(client, payload())).json()["alerts"][0]
    repeat = am_alert(annotations={"summary": "5xx above 20%"})
    another = am_alert(
        labels={"alertname": "HighErrorRate", "service": "orders"},
        fingerprint="orders",
    )
    response = await post_hook(client, payload(repeat, another))

    assert response.status_code == 202
    duplicate, new = response.json()["alerts"]
    assert duplicate == {**first, "duplicate": True}
    assert new["duplicate"] is False
    assert new["run_id"] != first["run_id"]
    assert await env.queue.waiting() == 2
    original = await env.store.load_run(UUID(first["run_id"]))
    assert original is not None
    alert = Alert.model_validate(original.graph.step("plan").inputs["alert"])
    assert alert.summary == "5xx above 5%"


async def test_the_same_alert_firing_again_later_starts_a_new_run(
    client: httpx.AsyncClient,
) -> None:
    first = (await post_hook(client, payload())).json()["alerts"][0]
    later = (await post_hook(client, payload(am_alert(startsAt="2026-12-15T22:00:00Z")))).json()

    assert later["alerts"][0]["run_id"] != first["run_id"]


async def test_resolved_and_unusable_alerts_are_ignored(
    env: Env, client: httpx.AsyncClient
) -> None:
    response = await post_hook(
        client,
        payload(
            am_alert(status="resolved"),
            am_alert(labels={"alertname": "NoService"}, fingerprint="f2"),
            am_alert(labels={"alertname": "X", "service": "orders"}, fingerprint=""),
        ),
    )

    outcomes = response.json()["alerts"]
    assert [o["ignored"] for o in outcomes] == ["resolved", "no alertname or service label", None]
    assert len(outcomes[2]["fingerprint"]) == 16
    assert await env.queue.waiting() == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic " + SECRET.get_secret_value()},
        {"Authorization": "Bearer "},
        {SIGNATURE_HEADER: "sha256=00"},
        {SIGNATURE_HEADER: "sha256=00", **BEARER},
    ],
)
async def test_wrong_credentials_are_401(
    headers: dict[str, str], env: Env, client: httpx.AsyncClient
) -> None:
    response = await post_hook(client, payload(), headers)

    assert_problem(response, 401, "unauthorized")
    assert response.headers["www-authenticate"] == "Bearer"
    assert env.store.runs == {}


async def test_a_signature_over_another_body_is_401(client: httpx.AsyncClient) -> None:
    response = await post_hook(client, payload(), {SIGNATURE_HEADER: sign(b"{}", SECRET)})

    assert_problem(response, 401)


async def test_a_bad_payload_is_422(client: httpx.AsyncClient) -> None:
    assert_problem(await post_hook(client, b'{"alerts": "no"}'), 422, "invalid-request")


@pytest.mark.parametrize("secret", [None, SecretStr("")])
async def test_without_a_secret_the_webhook_is_off(env: Env, secret: SecretStr | None) -> None:
    app = create_app(env.service, webhook_secret=secret)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://a") as c:
        response = await post_hook(c, payload())

    assert_problem(response, 503, "webhook-disabled")


# ---- the rest ------------------------------------------------------------------------------


async def test_health_and_openapi_docs(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/docs")).status_code == 200
    spec = (await client.get("/openapi.json")).json()
    assert set(spec["paths"]) >= {
        "/v1/runs",
        "/v1/runs/{run_id}",
        "/v1/runs/{run_id}/report",
        "/v1/webhooks/alertmanager",
    }
    responses = spec["paths"]["/v1/runs/{run_id}"]["get"]["responses"]
    assert "application/problem+json" in responses["404"]["content"]


async def test_an_unknown_route_is_a_problem(client: httpx.AsyncClient) -> None:
    assert_problem(await client.get("/v2/nothing"), 404)


async def test_before_the_service_is_ready_routes_answer_503() -> None:
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://a") as c:
        response = await c.get(f"/v1/runs/{uuid4()}")

    assert_problem(response, 503, "not-ready")


async def test_metrics_export_the_cache_counters(env: Env, client: httpx.AsyncClient) -> None:
    from incidentpilot.adapters.cache import InMemoryCache

    off = await client.get("/metrics")
    assert off.status_code == 200
    assert 'layer="tool",result="hit"} 0' in off.text

    env.service.cache = InMemoryCache()
    await env.service.cache.count("tool_hit")
    on = await client.get("/metrics")
    assert 'layer="tool",result="hit"} 1' in on.text
    assert on.headers["content-type"].startswith("text/plain")
