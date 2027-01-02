"""Accounts (ADR-0038): what a session allows, and what the answers must never reveal."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.cognito import CognitoIdentity
from incidentpilot.adapters.memory import InMemoryAccountStore
from incidentpilot.api import create_app
from incidentpilot.api.account_routes import SESSION_COOKIE
from incidentpilot.api.accounts import SESSION_LIFE, AccountService
from incidentpilot.domain.accounts import Account, device_name
from incidentpilot.domain.ports.identity import (
    CodeNeededError,
    IdentityError,
    NotConfirmedError,
    TooManyAttemptsError,
    WeakPasswordError,
    WrongCodeError,
    WrongCredentialsError,
)
from tests.unit.test_live_demo import Env

PASSWORD = "correct horse battery"  # noqa: S105 - a test value
APP_CODE = "654321"
ADA = {"email": "ada@example.org", "password": PASSWORD}


class People:
    """An IdentityProvider with a fixed emailed code."""

    def __init__(self) -> None:
        self.known: dict[str, tuple[Account, str]] = {}
        self.confirmed: set[str] = set()
        self.second_step: set[str] = set()

    async def sign_up(self, email: str, password: SecretStr) -> None:
        if email not in self.known:
            account = Account(id=uuid4(), email=email)
            self.known[email] = (account, password.get_secret_value())

    async def confirm(self, email: str, code: str) -> None:
        if code != "123456" or email not in self.known:
            raise WrongCodeError
        self.confirmed.add(email)

    async def resend_code(self, email: str) -> None: ...

    async def sign_in(self, email: str, password: SecretStr, code: str | None = None) -> Account:
        held = self.known.get(email)
        if held is None or held[1] != password.get_secret_value():
            raise WrongCredentialsError
        if email not in self.confirmed:
            raise NotConfirmedError
        if email in self.second_step and code is None:
            raise CodeNeededError
        if email in self.second_step and code != APP_CODE:
            raise WrongCodeError
        return held[0].model_copy(update={"two_factor": email in self.second_step})

    async def begin_two_factor(self, email: str, password: SecretStr) -> str:
        await self.sign_in(email, password)
        return "ABCD2345"

    async def finish_two_factor(self, email: str, password: SecretStr, code: str) -> None:
        await self.sign_in(email, password)
        if code != APP_CODE:
            raise WrongCodeError
        self.second_step.add(email)

    async def stop_two_factor(self, email: str, password: SecretStr, code: str) -> None:
        await self.sign_in(email, password, code)
        self.second_step.discard(email)

    async def forgot_password(self, email: str) -> None: ...

    async def reset_password(self, email: str, code: str, password: SecretStr) -> None:
        await self.confirm(email, code)
        self.known[email] = (self.known[email][0], password.get_secret_value())

    async def delete(self, email: str, password: SecretStr, code: str | None = None) -> Account:
        account = await self.sign_in(email, password, code)
        del self.known[email]
        return account


class Site:
    def __init__(self, **attempts: int) -> None:
        self.env = Env()
        self.store = InMemoryAccountStore()
        self.accounts = AccountService(People(), self.store, self.env.runs, **attempts)
        self.env.demo._on_started = self.accounts.add_run
        app = create_app(self.env.runs, demo=self.env.demo, accounts=self.accounts)
        self.transport = httpx.ASGITransport(app=app)

    def browser(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, base_url="https://site.test")


@pytest.fixture
def site() -> Site:
    return Site()


async def join(browser: httpx.AsyncClient, person: dict[str, str]) -> None:
    """Sign up, confirm the address and sign in."""
    assert (await browser.post("/v1/auth/signup", json=person)).status_code == 202
    assert (await browser.post("/v1/auth/login", json=person)).status_code == 403
    code = {"email": person["email"], "code": "123456"}
    assert (await browser.post("/v1/auth/confirm", json=code)).status_code == 204
    assert (await browser.post("/v1/auth/login", json=person)).status_code == 200


@pytest.fixture
async def ada(site: Site) -> AsyncIterator[httpx.AsyncClient]:
    """A browser that is signed in."""
    async with site.browser() as browser:
        await join(browser, ADA)
        yield browser


async def test_the_session_cookie_is_locked_down_and_only_its_hash_is_stored(
    site: Site, ada: httpx.AsyncClient
) -> None:
    header = (await ada.post("/v1/auth/login", json=ADA)).headers["set-cookie"]
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert part in header
    assert "Domain" not in header
    token = ada.cookies[SESSION_COOKIE]
    assert token not in site.store.sessions
    assert (await ada.get("/v1/account")).json()["email"] == ADA["email"]


async def test_a_signed_in_persons_demo_is_in_their_history_and_nobody_elses(
    site: Site, ada: httpx.AsyncClient
) -> None:
    assert (await ada.post("/v1/demo/runs", json={"preset": "stock-is-slow"})).status_code == 202
    await site.env.demo.wait()
    (entry,) = (await ada.get("/v1/account/runs")).json()
    assert entry["title"] == "Stock checks are slow"
    assert entry["status"] == "succeeded"
    assert UUID(entry["run_id"]) in site.env.store.runs

    async with site.browser() as stranger:
        assert (await stranger.get("/v1/account/runs")).status_code == 401
        assert (await stranger.post("/v1/demo/runs", json={"preset": "charges-fail"})).is_success
    await site.env.demo.wait()
    assert len((await ada.get("/v1/account/runs")).json()) == 1


async def test_a_run_can_be_taken_off_the_history_and_put_back(
    site: Site, ada: httpx.AsyncClient
) -> None:
    for preset in ("stock-is-slow", "charges-fail"):
        assert (await ada.post("/v1/demo/runs", json={"preset": preset})).status_code == 202
        await site.env.demo.wait()
        site.env.clock.time += timedelta(minutes=5)

    async def listed() -> list[str]:
        return [entry["run_id"] for entry in (await ada.get("/v1/account/runs")).json()]

    newest, oldest = await listed()
    body = {"run_id": newest}
    assert (await ada.post("/v1/account/runs/remove", json=body)).status_code == 204
    assert await listed() == [oldest]
    assert (await ada.get(f"/v1/runs/{newest}")).status_code == 200  # a shared link still works
    assert (await ada.post("/v1/account/runs/restore", json=body)).status_code == 204
    assert await listed() == [newest, oldest]  # back in its old place

    both = {"run_ids": [newest, oldest, str(uuid4())]}
    assert (await ada.post("/v1/account/runs/remove", json=both)).status_code == 204
    assert await listed() == []
    assert (await ada.post("/v1/account/runs/restore", json=both)).status_code == 204
    assert await listed() == [newest, oldest]

    only = await ada.get("/v1/account/runs", params={"preset": "charges-fail", "limit": 1})
    assert [entry["run_id"] for entry in only.json()] == [newest]
    assert "link" not in only.headers  # the other one is of another kind

    unknown = await ada.post("/v1/account/runs/remove", json={"run_id": str(uuid4())})
    assert unknown.status_code == 404
    bad: list[dict[str, Any]] = [{}, {"run_ids": []}, {"run_ids": [str(uuid4())] * 41}]
    for nothing in bad:
        assert (await ada.post("/v1/account/runs/remove", json=nothing)).status_code == 422
    most = json.dumps({"run_ids": [str(uuid4()) for _ in range(40)]}, separators=(",", ":"))
    assert len(most) <= 2000  # what the public proxy lets through (Caddyfile)
    async with site.browser() as stranger:
        for path in ("remove", "restore"):
            answer = await stranger.post(f"/v1/account/runs/{path}", json=body)
            assert answer.status_code == 401
    assert await listed() == [newest, oldest]


async def test_signing_out_ends_the_session_on_the_server(
    site: Site, ada: httpx.AsyncClient
) -> None:
    token = ada.cookies[SESSION_COOKIE]
    assert (await ada.post("/v1/auth/logout")).status_code == 204
    async with site.browser() as replay:
        replay.cookies.set(SESSION_COOKIE, token)
        assert (await replay.get("/v1/account")).status_code == 401


async def test_sessions_expire(site: Site, ada: httpx.AsyncClient) -> None:
    site.env.clock.time += SESSION_LIFE + timedelta(seconds=1)
    assert (await ada.get("/v1/account")).status_code == 401


async def test_a_password_reset_signs_out_everywhere(ada: httpx.AsyncClient) -> None:
    body = {"email": ADA["email"], "code": "123456", "password": "a brand new password"}
    assert (await ada.post("/v1/auth/reset", json=body)).status_code == 204
    assert (await ada.get("/v1/account")).status_code == 401
    assert (await ada.post("/v1/auth/login", json=ADA)).status_code == 401


MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
PHONE = "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko)"


@pytest.mark.parametrize(
    ("said", "name"),
    [
        (f"{MAC} Version/26.1 Safari/605.1.15", "Safari on Mac"),
        (f"{MAC} Chrome/143.0.0.0 Safari/537.36", "Chrome on Mac"),
        (f"{MAC} Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0", "Edge on Mac"),
        (f"{PHONE} Chrome/143.0.0.0 Mobile Safari/537.36", "Chrome on Android"),
        (
            "Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0",
            "Firefox on Linux",
        ),
        ("curl/8.5.0 Windows", "Windows"),
        ("Chrome/143", "Chrome"),
        ("<script>alert(1)</script>", ""),
        (None, ""),
    ],
)
def test_a_device_is_named_by_its_browser_and_system(said: str | None, name: str) -> None:
    assert device_name(said) == name


async def test_people_see_where_they_are_signed_in_and_can_sign_a_device_out(
    site: Site, ada: httpx.AsyncClient
) -> None:
    async with site.browser() as phone, site.browser() as laptop:
        for browser, agent in ((phone, f"{PHONE} Chrome/143.0"), (laptop, f"{MAC} Safari/605")):
            site.env.clock.time += timedelta(minutes=5)
            signed_in = await browser.post(
                "/v1/auth/login", json=ADA, headers={"User-Agent": agent}
            )
            assert signed_in.status_code == 200

        async def listed() -> dict[str, tuple[str, bool]]:
            devices = (await laptop.get("/v1/account/devices")).json()
            assert all(
                set(d) == {"id", "name", "opened_at", "last_seen_at", "current"} for d in devices
            )
            return {d["name"]: (d["id"], d["current"]) for d in devices}

        held = await listed()
        assert {name: current for name, (_, current) in held.items()} == {
            "Safari on Mac": True,
            "Chrome on Android": False,
            "": False,  # the test's first browser says nothing about itself
        }
        body = {"device_id": held["Chrome on Android"][0]}
        assert (await laptop.post("/v1/account/devices/remove", json=body)).status_code == 204
        assert (await phone.get("/v1/account")).status_code == 401
        assert (await laptop.post("/v1/account/devices/remove", json=body)).status_code == 404

        assert (await laptop.post("/v1/account/devices/remove-others")).status_code == 204
        assert list(await listed()) == ["Safari on Mac"]
        assert (await ada.get("/v1/account/devices")).status_code == 401


async def test_nobody_can_sign_someone_elses_device_out(site: Site, ada: httpx.AsyncClient) -> None:
    (device,) = (await ada.get("/v1/account/devices")).json()
    async with site.browser() as other:
        bob = {"email": "bob@example.org", "password": PASSWORD}
        await other.post("/v1/auth/signup", json=bob)
        await other.post("/v1/auth/confirm", json={"email": bob["email"], "code": "123456"})
        assert (await other.post("/v1/auth/login", json=bob)).status_code == 200
        body = {"device_id": device["id"]}
        assert (await other.post("/v1/account/devices/remove", json=body)).status_code == 404
        assert (await other.post("/v1/account/devices/remove-others")).status_code == 204
    assert (await ada.get("/v1/account")).status_code == 200


async def test_deleting_needs_the_password_and_removes_everything(
    site: Site, ada: httpx.AsyncClient
) -> None:
    refused = await ada.post("/v1/account/delete", json={"password": "a wrong one"})
    assert refused.status_code == 401
    assert site.store.accounts
    assert (await ada.post("/v1/account/delete", json={"password": PASSWORD})).status_code == 204
    assert [site.store.accounts, site.store.sessions, site.store.history] == [{}, {}, {}]
    assert (await ada.post("/v1/auth/login", json=ADA)).status_code == 401


async def test_answers_do_not_reveal_who_has_an_account(site: Site, ada: httpx.AsyncClient) -> None:
    async with site.browser() as other:
        for path, extra in (("signup", {"password": PASSWORD}), ("forgot", {}), ("resend", {})):
            known = await other.post(f"/v1/auth/{path}", json={"email": ADA["email"], **extra})
            new = await other.post(f"/v1/auth/{path}", json={"email": "new@example.org", **extra})
            assert (known.status_code, known.text) == (new.status_code, new.text)
        wrong = await other.post("/v1/auth/login", json={**ADA, "password": "wrong password"})
        nobody = await other.post("/v1/auth/login", json={**ADA, "email": "no@example.org"})
        assert wrong.json() == nobody.json()


async def test_guessing_passwords_is_stopped_per_email_and_per_visitor(site: Site) -> None:
    async with site.browser() as browser:

        async def login(email: str, visitor: str) -> int:
            body = {"email": email, "password": "a guess"}
            headers = {"X-Demo-Visitor": visitor}
            return (await browser.post("/v1/auth/login", json=body, headers=headers)).status_code

        same_email = [await login("ada@example.org", f"v{n}") for n in range(9)]
        assert same_email == [401] * 8 + [429]
        same_visitor = [await login(f"p{n}@example.org", "v") for n in range(21)]
        assert same_visitor == [401] * 20 + [429]
        site.env.clock.time += timedelta(minutes=16)
        assert await login("ada@example.org", "v") == 401


async def test_passwords_are_never_repeated(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    async with site.browser() as browser:
        short = await browser.post("/v1/auth/signup", json={**ADA, "password": "short-pw"})
        assert short.status_code == 422
        assert "short-pw" not in short.text
        assert "no-store" in short.headers["cache-control"]
        bad = await browser.post("/v1/auth/login", json=ADA)
    assert PASSWORD not in bad.text + caplog.text


async def test_a_server_without_accounts_says_so() -> None:
    transport = httpx.ASGITransport(app=create_app(Env().runs))
    async with httpx.AsyncClient(transport=transport, base_url="https://site.test") as browser:
        assert (await browser.get("/v1/account")).status_code == 404
        assert (await browser.post("/v1/auth/login", json=ADA)).status_code == 404


# ---- Cognito -------------------------------------------------------------------------------


def cognito(answers: dict[str, Any], seen: list[tuple[str, Any]]) -> CognitoIdentity:
    def pool(request: httpx.Request) -> httpx.Response:
        operation = request.headers["x-amz-target"].rpartition(".")[2]
        seen.append((operation, json.loads(request.content)))
        answer = answers.get(operation, {})
        if isinstance(answer, str):
            return httpx.Response(400, json={"__type": answer, "message": "m"})
        return httpx.Response(200, json=answer)

    http = httpx.AsyncClient(transport=httpx.MockTransport(pool))
    return CognitoIdentity(http, "ap-southeast-2", "client")


async def test_cognito_signs_in_and_reads_who_it_is() -> None:
    person, seen = uuid4(), list[tuple[str, Any]]()
    attributes = [{"Name": "sub", "Value": str(person)}, {"Name": "email", "Value": "a@b.co"}]
    answers = {
        "InitiateAuth": {"AuthenticationResult": {"AccessToken": "t"}},
        "GetUser": {"UserAttributes": attributes},
    }
    identity = cognito(answers, seen)
    assert await identity.sign_in("a@b.co", SecretStr("p")) == Account(id=person, email="a@b.co")
    await identity.delete("a@b.co", SecretStr("p"))
    assert [name for name, _ in seen] == [
        "InitiateAuth",
        "GetUser",
        "InitiateAuth",
        "GetUser",
        "DeleteUser",
    ]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ("NotAuthorizedException", WrongCredentialsError),
        ("UserNotFoundException", WrongCredentialsError),
        ("UserNotConfirmedException", NotConfirmedError),
        ("LimitExceededException", TooManyAttemptsError),
        ("InternalErrorException", IdentityError),
    ],
)
async def test_cognito_errors_become_ours(answer: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        await cognito({"InitiateAuth": answer}, []).sign_in("a@b.co", SecretStr("p"))


async def test_cognito_hides_whether_an_address_is_known() -> None:
    for answer in ("UsernameExistsException", "LimitExceededException"):
        seen = list[tuple[str, Any]]()
        await cognito({"SignUp": answer}, seen).sign_up("a@b.co", SecretStr("p"))
        assert [name for name, _ in seen] == ["SignUp", "ResendConfirmationCode"]
    with pytest.raises(WeakPasswordError):
        await cognito({"SignUp": "InvalidPasswordException"}, []).sign_up("a@b.co", SecretStr("p"))
    with pytest.raises(WrongCodeError):
        await cognito({"ConfirmSignUp": "NotAuthorizedException"}, []).confirm("a@b.co", "1")
    with pytest.raises(WrongCodeError):
        await cognito({"ConfirmForgotPassword": "ExpiredCodeException"}, []).reset_password(
            "a@b.co", "1", SecretStr("p")
        )
    for operation, call in (
        ("ForgotPassword", "forgot_password"),
        ("ResendConfirmationCode", "resend_code"),
    ):
        await getattr(cognito({operation: "InvalidParameterException"}, []), call)("a@b.co")
        with pytest.raises(TooManyAttemptsError):
            await getattr(cognito({operation: "LimitExceededException"}, []), call)("a@b.co")
