"""Team access with roles, and the audit log (ADR-0048)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from incidentpilot.adapters.access_file import (
    KEY_PREFIX,
    AccessFileError,
    load_access,
    main,
    new_member,
)
from incidentpilot.adapters.audit import InMemoryAuditLog
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.api import create_app
from incidentpilot.api.access import bearer
from incidentpilot.api.approvals import FixReview
from incidentpilot.bootstrap import create_api
from incidentpilot.config import Settings
from incidentpilot.domain.access import AccessList, Action, Member, Role, allows, key_hash
from incidentpilot.domain.audit import ALERTMANAGER, AuditEvent, Outcome
from incidentpilot.domain.run import RunStatus
from tests.support.fixes import FakeChangeRequests, FakeCodebase
from tests.unit import test_api, test_approvals

KEYS = {role: f"{KEY_PREFIX}{role.value}-test-key-0123456789" for role in Role}
ACCESS = AccessList(
    members=tuple(
        Member(name=f"{role.value}-person", role=role, team="platform", key_sha256=key_hash(k))
        for role, k in KEYS.items()
    )
)


def auth(role: Role) -> dict[str, str]:
    return {"Authorization": f"Bearer {KEYS[role]}"}


# ---------- domain ----------


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.VIEWER, {Action.READ_RUNS}),
        (Role.RESPONDER, {Action.READ_RUNS, Action.START_RUNS}),
        (Role.APPROVER, {Action.READ_RUNS, Action.START_RUNS, Action.DECIDE_FIXES}),
        (Role.ADMIN, set(Action)),
    ],
)
def test_roles_add_up(role: Role, allowed: set[Action]) -> None:
    assert {a for a in Action if allows(role, a)} == allowed


def test_a_key_finds_its_member_and_nothing_else_does() -> None:
    member = ACCESS.member(KEYS[Role.APPROVER])
    assert member is not None
    assert member.name == "approver-person"
    assert ACCESS.member(f"  {KEYS[Role.APPROVER]}  ") == member
    assert ACCESS.member("ipk_not-a-key") is None
    assert ACCESS.member("") is None
    assert ACCESS.member(None) is None
    assert ACCESS.member(key_hash(KEYS[Role.APPROVER])) is None


def test_a_member_holds_a_hash_never_a_key() -> None:
    with pytest.raises(ValidationError, match="never the key itself"):
        Member(name="parth", role=Role.ADMIN, key_sha256=KEYS[Role.ADMIN])


def test_names_and_keys_are_unique() -> None:
    one = Member(name="Parth", role=Role.ADMIN, key_sha256=key_hash("a" * 30))
    same_name = Member(name="parth", role=Role.VIEWER, key_sha256=key_hash("b" * 30))
    same_key = Member(name="other", role=Role.VIEWER, key_sha256=key_hash("a" * 30))
    with pytest.raises(ValidationError, match="same name"):
        AccessList(members=(one, same_name))
    with pytest.raises(ValidationError, match="same key"):
        AccessList(members=(one, same_key))


@pytest.mark.parametrize("name", ["", "a<b>", "x" * 101, "new\nline"])
def test_odd_names_are_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        Member(name=name, role=Role.VIEWER, key_sha256=key_hash("k" * 30))


def test_bearer_reads_only_bearer_headers() -> None:
    assert bearer("Bearer abc") == "abc"
    assert bearer("bearer  abc ") == "abc"
    assert bearer("Basic abc") is None
    assert bearer("Bearer ") is None
    assert bearer(None) is None


# ---------- the access file ----------


def test_a_new_member_gets_a_random_prefixed_key(tmp_path: Path) -> None:
    key, member = new_member("parth", Role.ADMIN, "platform")
    other, _ = new_member("parth", Role.ADMIN)
    assert key.startswith(KEY_PREFIX)
    assert len(key) > 40
    assert key != other
    assert member.key_sha256 == key_hash(key)
    path = tmp_path / "access.json"
    path.write_text(json.dumps({"members": [member.model_dump(mode="json")]}))
    assert load_access(path).member(key) == member


def test_the_key_maker_prints_the_key_once_and_a_line_without_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parth", "approver", "--team", "platform"]) == 0
    lines = capsys.readouterr().out.splitlines()
    key = lines[1]
    member = Member.model_validate_json(lines[-1])
    assert member.key_sha256 == key_hash(key)
    assert key not in lines[-1]
    assert member.role is Role.APPROVER


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "cannot read"),
        ("not json", "not a valid access list"),
        ('{"members": []}', "lists nobody"),
        ('{"members": [{"name": "a", "role": "boss", "key_sha256": "x"}]}', "not a valid"),
    ],
)
def test_a_wrong_access_file_stops_the_api(
    tmp_path: Path, content: str | None, message: str
) -> None:
    path = tmp_path / "access.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(AccessFileError, match=message):
        load_access(path)


def test_the_api_factory_refuses_a_wrong_access_file(tmp_path: Path) -> None:
    path = tmp_path / "missing.json"
    settings = Settings(_env_file=None, access_file=path)
    with pytest.raises(AccessFileError):
        create_api(settings)


# ---------- the in-memory audit log ----------


def event(actor: str, action: str, n: int = 0) -> AuditEvent:
    return AuditEvent(
        at=test_api.NOW, actor=actor, action=action, outcome=Outcome.ALLOWED, detail=str(n)
    )


async def test_the_audit_log_reads_newest_first_and_filters() -> None:
    log = InMemoryAuditLog(max_events=100)
    for n in range(5):
        await log.record(event("parth" if n % 2 else "dev", "runs:start", n))
    await log.record(event("parth", "fixes:approve", 9))
    assert [e.detail for e in await log.recent(3)] == ["9", "4", "3"]
    assert [e.detail for e in await log.recent(10, actor="parth")] == ["9", "3", "1"]
    assert [e.detail for e in await log.recent(10, action="fixes:approve")] == ["9"]


async def test_the_audit_log_keeps_only_the_newest() -> None:
    log = InMemoryAuditLog(max_events=100)
    for n in range(150):
        await log.record(event("a", "runs:start", n))
    found = await log.recent(500)
    assert len(found) == 100
    assert found[-1].detail == "50"


# ---------- starting runs ----------


@pytest.fixture
def runs_env() -> test_api.Env:
    env = test_api.Env(FakeLLM(responder=lambda _: test_api.PLAN))
    env.service.audit = InMemoryAuditLog()
    return env


async def client_for(env: Any, access: AccessList | None = ACCESS, **kw: Any) -> httpx.AsyncClient:
    app = create_app(env.service, access=access, **kw)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://api")


@pytest.fixture
async def runs(runs_env: test_api.Env) -> AsyncIterator[httpx.AsyncClient]:
    async with await client_for(runs_env, webhook_secret=test_api.SECRET) as c:
        yield c


async def audit_of(env: Any) -> list[AuditEvent]:
    assert env.service.audit is not None
    found: list[AuditEvent] = await env.service.audit.recent(100)
    return found


async def start(client: httpx.AsyncClient, headers: dict[str, str]) -> httpx.Response:
    return await client.post(
        "/v1/runs", json={"alert": test_api.ALERT}, headers={**test_api.key(), **headers}
    )


async def test_a_responder_starts_a_run_and_it_is_audited(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    response = await start(runs, auth(Role.RESPONDER))
    assert response.status_code == 202
    (recorded,) = await audit_of(runs_env)
    assert recorded.actor == "responder-person"
    assert recorded.role == "responder"
    assert recorded.team == "platform"
    assert recorded.action == "runs:start"
    assert recorded.outcome is Outcome.ALLOWED
    assert recorded.target == f"run:{response.json()['id']}"
    assert recorded.detail == "alert:HighErrorRate:payments"


async def test_a_replayed_start_is_audited_once(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    headers = {**test_api.key(), **auth(Role.ADMIN)}
    for _ in range(2):
        await runs.post("/v1/runs", json={"alert": test_api.ALERT}, headers=headers)
    assert len(await audit_of(runs_env)) == 1


async def test_no_key_or_an_unknown_key_is_401_and_audited(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    test_api.assert_problem(await start(runs, {}), 401, "unauthorized")
    test_api.assert_problem(
        await start(runs, {"Authorization": "Bearer ipk_guess"}), 401, "unauthorized"
    )
    assert runs_env.queue.pending == type(runs_env.queue.pending)()
    unknown, missing = await audit_of(runs_env)
    assert (missing.actor, missing.outcome, missing.detail) == (
        "anonymous",
        Outcome.DENIED,
        "no key",
    )
    assert unknown.actor == "unknown key"
    assert "ipk_guess" not in unknown.model_dump_json()


async def test_a_viewer_may_not_start_a_run(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    response = await start(runs, auth(Role.VIEWER))
    test_api.assert_problem(response, 403, "forbidden")
    assert not runs_env.store.runs
    (refused,) = await audit_of(runs_env)
    assert (refused.actor, refused.outcome) == ("viewer-person", Outcome.DENIED)


async def test_reading_runs_stays_open(runs_env: test_api.Env, runs: httpx.AsyncClient) -> None:
    started = await start(runs, auth(Role.RESPONDER))
    response = await runs.get(f"/v1/runs/{started.json()['id']}")
    assert response.status_code == 200


async def test_without_an_access_list_starting_is_open_and_audited_as_anonymous(
    runs_env: test_api.Env,
) -> None:
    async with await client_for(runs_env, access=None) as client:
        assert (await start(client, {})).status_code == 202
    (recorded,) = await audit_of(runs_env)
    assert recorded.actor == "anonymous"
    assert recorded.outcome is Outcome.ALLOWED


async def test_webhook_runs_are_audited_as_alertmanager(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    response = await test_api.post_hook(runs, test_api.payload())
    assert response.status_code == 202
    (recorded,) = await audit_of(runs_env)
    assert recorded.actor == ALERTMANAGER
    assert recorded.target == f"run:{response.json()['alerts'][0]['run_id']}"


async def test_a_duplicate_webhook_alert_is_not_audited_again(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    await test_api.post_hook(runs, test_api.payload())
    await test_api.post_hook(runs, test_api.payload())
    assert len(await audit_of(runs_env)) == 1


# ---------- deciding fixes ----------


@pytest.fixture
def fixes_env() -> test_approvals.Env:
    env = test_approvals.Env(FixReview(FakeCodebase(), FakeChangeRequests()))
    env.service.audit = InMemoryAuditLog()
    return env


async def decide(
    env: test_approvals.Env,
    action: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    *,
    access: AccessList | None = ACCESS,
    token: SecretStr | None = test_approvals.TOKEN,
) -> tuple[httpx.Response, Any]:
    run = await env.saved(test_approvals.waiting_run())
    async with await client_for(env, access=access, approval_token=token) as client:
        response = await client.post(
            f"/v1/runs/{run.id}/{action}", json=body or {}, headers=headers
        )
    return response, run


async def test_an_approver_approves_under_their_own_name(fixes_env: test_approvals.Env) -> None:
    response, run = await decide(
        fixes_env, "approve", auth(Role.APPROVER), {"approver": "someone else", "comment": "ok"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["fix"]["approval"]["approver"] == "approver-person"
    (recorded,) = await audit_of(fixes_env)
    assert recorded.action == "fixes:approve"
    assert recorded.actor == "approver-person"
    assert recorded.target == f"run:{run.id}"
    assert recorded.detail == "ok"


async def test_a_responder_may_not_decide(fixes_env: test_approvals.Env) -> None:
    response, run = await decide(fixes_env, "reject", auth(Role.RESPONDER))
    test_api.assert_problem(response, 403, "forbidden")
    saved = await fixes_env.store.load_run(run.id)
    assert saved is not None
    assert saved.status is RunStatus.WAITING_APPROVAL
    (refused,) = await audit_of(fixes_env)
    assert refused.action == "fixes:decide"
    assert refused.outcome is Outcome.DENIED


async def test_the_shared_token_is_refused_once_there_is_an_access_list(
    fixes_env: test_approvals.Env,
) -> None:
    response, _ = await decide(fixes_env, "approve", test_approvals.AUTH, {"approver": "x"})
    test_api.assert_problem(response, 401, "unauthorized")


async def test_without_an_access_list_the_shared_token_still_works_and_is_audited(
    fixes_env: test_approvals.Env,
) -> None:
    response, _ = await decide(
        fixes_env, "reject", test_approvals.AUTH, {"approver": "parth"}, access=None
    )
    assert response.status_code == 200
    (recorded,) = await audit_of(fixes_env)
    assert recorded.actor == "parth (shared approval token)"
    assert recorded.action == "fixes:reject"


async def test_the_shared_token_needs_a_name(fixes_env: test_approvals.Env) -> None:
    response, _ = await decide(fixes_env, "reject", test_approvals.AUTH, {}, access=None)
    test_api.assert_problem(response, 422, "approver-required")


async def test_a_wrong_shared_token_is_audited(fixes_env: test_approvals.Env) -> None:
    response, _ = await decide(
        fixes_env, "approve", {"Authorization": "Bearer nope"}, {"approver": "x"}, access=None
    )
    test_api.assert_problem(response, 401, "unauthorized")
    (refused,) = await audit_of(fixes_env)
    assert (refused.outcome, refused.detail) == (Outcome.DENIED, "wrong token")


async def test_a_failed_change_request_is_audited_as_failed() -> None:
    env = test_approvals.Env(
        FixReview(FakeCodebase(), FakeChangeRequests(RuntimeError("forge down")))
    )
    env.service.audit = InMemoryAuditLog()
    response, _ = await decide(env, "approve", auth(Role.ADMIN))
    assert response.status_code == 502
    (failed,) = await audit_of(env)
    assert failed.outcome is Outcome.FAILED
    assert failed.actor == "admin-person"


# ---------- reading the audit log ----------


async def test_an_admin_reads_the_audit_log_and_that_is_audited(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    await start(runs, auth(Role.RESPONDER))
    await start(runs, auth(Role.VIEWER))
    response = await runs.get("/v1/audit", headers=auth(Role.ADMIN))
    assert response.status_code == 200
    actions = [(e["actor"], e["outcome"]) for e in response.json()]
    assert actions == [("viewer-person", "denied"), ("responder-person", "allowed")]
    filtered = await runs.get("/v1/audit?actor=responder-person", headers=auth(Role.ADMIN))
    assert [e["actor"] for e in filtered.json()] == ["responder-person"]
    newest = (await audit_of(runs_env))[0]
    assert (newest.action, newest.actor) == ("audit:read", "admin-person")


@pytest.mark.parametrize("role", [Role.VIEWER, Role.RESPONDER, Role.APPROVER])
async def test_only_admins_read_the_audit_log(runs: httpx.AsyncClient, role: Role) -> None:
    test_api.assert_problem(await runs.get("/v1/audit", headers=auth(role)), 403, "forbidden")


async def test_the_audit_log_cannot_be_read_without_an_access_list(
    runs_env: test_api.Env,
) -> None:
    async with await client_for(runs_env, access=None) as client:
        test_api.assert_problem(await client.get("/v1/audit"), 503, "audit-disabled")


async def test_a_failing_audit_store_never_fails_the_request(
    runs_env: test_api.Env, runs: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken(InMemoryAuditLog):
        async def record(self, event: AuditEvent) -> None:
            raise RuntimeError("database down")

    runs_env.service.audit = Broken()
    assert (await start(runs, auth(Role.RESPONDER))).status_code == 202
    assert any("could not write the audit event" in m for m in caplog.messages)


async def test_no_audit_store_records_nothing(
    runs_env: test_api.Env, runs: httpx.AsyncClient
) -> None:
    runs_env.service.audit = None
    assert (await start(runs, auth(Role.RESPONDER))).status_code == 202
