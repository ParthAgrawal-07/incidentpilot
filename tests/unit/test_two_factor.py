"""Two-factor sign-in (ADR-0061): the second step cannot be skipped, and Cognito's side of it."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import struct
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.cognito import CognitoIdentity
from incidentpilot.adapters.memory import InMemoryFlagStore
from incidentpilot.api.flags import FeatureFlags
from incidentpilot.domain.flags import Flag
from incidentpilot.domain.ports.identity import (
    CodeNeededError,
    IdentityError,
    WrongCodeError,
    WrongCredentialsError,
)
from tests.unit.test_accounts import ADA, APP_CODE, PASSWORD, Site

ATTEMPTS = 20
OWN = {"password": PASSWORD}
WITH_CODE = {"password": PASSWORD, "code": APP_CODE}


def offer(site: Site, on: bool = True) -> None:
    store = InMemoryFlagStore()
    store.flags = {Flag.TWO_FACTOR: on}
    site.env.runs.flags = FeatureFlags(store)


@pytest.fixture
def site() -> Site:
    site = Site(attempts_per_visitor=ATTEMPTS, attempts_per_email=ATTEMPTS)
    offer(site)
    return site


@pytest.fixture
async def ada(site: Site) -> AsyncIterator[httpx.AsyncClient]:
    async with site.browser() as browser:
        await browser.post("/v1/auth/signup", json=ADA)
        await browser.post("/v1/auth/confirm", json={"email": ADA["email"], "code": "123456"})
        assert (await browser.post("/v1/auth/login", json=ADA)).status_code == 200
        yield browser


async def turn_on(browser: httpx.AsyncClient) -> None:
    assert (await browser.post("/v1/account/two-factor/start", json=OWN)).status_code == 200
    done = await browser.post("/v1/account/two-factor/finish", json=WITH_CODE)
    assert done.status_code == 204


async def test_turning_it_on_needs_a_first_code(ada: httpx.AsyncClient) -> None:
    before = (await ada.get("/v1/account")).json()
    assert (before["two_factor"], before["two_factor_offered"]) == (False, True)
    started = await ada.post("/v1/account/two-factor/start", json=OWN)
    assert "no-store" in started.headers["cache-control"]
    address = urlsplit(started.json()["uri"])
    assert (address.scheme, address.netloc) == ("otpauth", "totp")
    assert address.path == "/IncidentPilot%3Aada%40example.org"
    assert parse_qs(address.query) == {
        "secret": [started.json()["key"]],
        "issuer": ["IncidentPilot"],
    }
    wrong = await ada.post("/v1/account/two-factor/finish", json={**OWN, "code": "000000"})
    assert wrong.status_code == 422
    assert not (await ada.get("/v1/account")).json()["two_factor"]
    await turn_on(ada)
    assert (await ada.get("/v1/account")).json()["two_factor"]


async def test_the_password_alone_no_longer_signs_in(site: Site, ada: httpx.AsyncClient) -> None:
    await turn_on(ada)
    async with site.browser() as other:
        refused = await other.post("/v1/auth/login", json=ADA)
        assert refused.status_code == 403
        assert refused.json()["type"].endswith(":code-needed")
        assert not other.cookies
        wrong = await other.post("/v1/auth/login", json={**ADA, "code": "000000"})
        assert (wrong.status_code, len(other.cookies)) == (422, 0)
        # Someone who does not know the password must not learn that there is a second step.
        guess = await other.post("/v1/auth/login", json={**ADA, "password": "a wrong guess"})
        assert guess.json()["type"].endswith(":wrong-credentials")
        entered = await other.post("/v1/auth/login", json={**ADA, "code": APP_CODE})
        assert entered.status_code == 200
        assert entered.json()["two_factor"]


async def test_codes_cannot_be_guessed_for_long(site: Site, ada: httpx.AsyncClient) -> None:
    await turn_on(ada)
    async with site.browser() as other:
        answers = [
            (await other.post("/v1/auth/login", json={**ADA, "code": f"{n:06}"})).status_code
            for n in range(ATTEMPTS)
        ]
    assert answers[-1] == 429


async def test_turning_it_off_and_deleting_need_the_code(ada: httpx.AsyncClient) -> None:
    await turn_on(ada)
    without = await ada.post("/v1/account/delete", json=OWN)
    assert (without.status_code, without.json()["type"].split(":")[-1]) == (403, "code-needed")
    assert (await ada.post("/v1/account/two-factor/stop", json=OWN)).status_code == 422
    assert (await ada.post("/v1/account/two-factor/stop", json=WITH_CODE)).status_code == 204
    assert not (await ada.get("/v1/account")).json()["two_factor"]
    await turn_on(ada)
    assert (await ada.post("/v1/account/delete", json=WITH_CODE)).status_code == 204


async def test_it_is_not_offered_until_the_flag_is_on_but_goes_on_working(
    site: Site, ada: httpx.AsyncClient
) -> None:
    await turn_on(ada)
    offer(site, on=False)
    view = (await ada.get("/v1/account")).json()
    assert (view["two_factor"], view["two_factor_offered"]) == (True, False)
    assert (await ada.post("/v1/account/two-factor/start", json=OWN)).status_code == 404
    async with site.browser() as other:
        assert (await other.post("/v1/auth/login", json=ADA)).status_code == 403
    assert (await ada.post("/v1/account/two-factor/stop", json=WITH_CODE)).status_code == 204


async def test_only_the_signed_in_person_can_change_it(site: Site) -> None:
    async with site.browser() as stranger:
        for step, body in (("start", OWN), ("finish", WITH_CODE), ("stop", WITH_CODE)):
            answer = await stranger.post(f"/v1/account/two-factor/{step}", json=body)
            assert answer.status_code == 401


# ---- Cognito -------------------------------------------------------------------------------


def totp(key: str, at: int) -> str:
    """RFC 6238 with SHA-1 and 6 digits, as Cognito and authenticator apps do it."""
    digest = hmac.digest(base64.b32decode(key), struct.pack(">Q", at // 30), "sha1")
    start = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[start : start + 4])[0] & 0x7FFFFFFF) % 10**6:06}"


class Pool:
    """The part of a user pool that this needs, with the rules of Cognito's API reference."""

    def __init__(self) -> None:
        self.person, self.now = str(uuid4()), 1_800_000_000
        self.allows_apps, self.asks = True, False
        self.pending = self.key = ""
        self.tokens = 0
        self.seen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.headers["x-amz-target"].rpartition(".")[2]
        self.seen.append(name)
        answer = getattr(self, name)(json.loads(request.content))
        if isinstance(answer, str):
            return httpx.Response(400, json={"__type": answer, "message": "m"})
        return httpx.Response(200, json=answer)

    def _signed_in(self) -> dict[str, Any]:
        self.tokens += 1
        return {"AuthenticationResult": {"AccessToken": f"token-{self.tokens}"}}

    def InitiateAuth(self, body: dict[str, Any]) -> Any:  # noqa: N802
        if body["AuthParameters"]["PASSWORD"] != PASSWORD:
            return "NotAuthorizedException"
        if not self.asks:
            return self._signed_in()
        return {
            "ChallengeName": "SOFTWARE_TOKEN_MFA",
            "Session": "s",
            "ChallengeParameters": {"USER_ID_FOR_SRP": self.person},
        }

    def RespondToAuthChallenge(self, body: dict[str, Any]) -> Any:  # noqa: N802
        given = body["ChallengeResponses"]
        assert (body["Session"], given["USERNAME"]) == ("s", self.person)
        right = given["SOFTWARE_TOKEN_MFA_CODE"] == totp(self.key, self.now)
        return self._signed_in() if right else "CodeMismatchException"

    def GetUser(self, _: dict[str, Any]) -> Any:  # noqa: N802
        attributes = {"sub": self.person, "email": ADA["email"]}
        return {
            "UserAttributes": [{"Name": k, "Value": v} for k, v in attributes.items()],
            **({"UserMFASettingList": ["SOFTWARE_TOKEN_MFA"]} if self.asks else {}),
        }

    def AssociateSoftwareToken(self, _: dict[str, Any]) -> Any:  # noqa: N802
        if not self.allows_apps:
            return "SoftwareTokenMFANotFoundException"
        self.pending = base64.b32encode(uuid4().bytes + uuid4().bytes[:4]).decode()
        return {"SecretCode": self.pending}

    def VerifySoftwareToken(self, body: dict[str, Any]) -> Any:  # noqa: N802
        if body["UserCode"] != totp(self.pending, self.now):
            return "EnableSoftwareTokenMFAException"
        self.key = self.pending
        return {"Status": "SUCCESS"}

    def SetUserMFAPreference(self, body: dict[str, Any]) -> Any:  # noqa: N802
        self.asks = body["SoftwareTokenMfaSettings"]["Enabled"]
        return {}

    def DeleteUser(self, _: dict[str, Any]) -> Any:  # noqa: N802
        return {}


@pytest.fixture
def pool() -> Pool:
    return Pool()


@pytest.fixture
def identity(pool: Pool) -> CognitoIdentity:
    http = httpx.AsyncClient(transport=httpx.MockTransport(pool))
    return CognitoIdentity(http, "ap-southeast-2", "client")


async def test_cognito_from_setting_up_to_turning_off(
    pool: Pool, identity: CognitoIdentity, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    email, password = ADA["email"], SecretStr(PASSWORD)
    key = await identity.begin_two_factor(email, password)
    assert not (await identity.sign_in(email, password)).two_factor  # nothing has changed yet
    with pytest.raises(WrongCodeError):
        await identity.finish_two_factor(email, password, "000000")
    await identity.finish_two_factor(email, password, totp(key, pool.now))

    with pytest.raises(CodeNeededError):
        await identity.sign_in(email, password)
    with pytest.raises(WrongCodeError):
        await identity.sign_in(email, password, "000000")
    with pytest.raises(WrongCredentialsError):
        await identity.sign_in(email, SecretStr("a guess"), totp(key, pool.now))
    assert (await identity.sign_in(email, password, totp(key, pool.now))).two_factor

    with pytest.raises(CodeNeededError):
        await identity.delete(email, password)
    assert "DeleteUser" not in pool.seen
    await identity.stop_two_factor(email, password, totp(key, pool.now))
    assert not (await identity.sign_in(email, password)).two_factor
    assert key not in caplog.text


async def test_a_pool_that_allows_no_apps_is_a_problem_of_the_server(
    pool: Pool, identity: CognitoIdentity, caplog: pytest.LogCaptureFixture
) -> None:
    pool.allows_apps = False
    with pytest.raises(IdentityError) as refused:
        await identity.begin_two_factor(ADA["email"], SecretStr(PASSWORD))
    assert type(refused.value) is IdentityError  # answered with 503, not as a mistake of theirs
    assert "SoftwareTokenMFANotFoundException" in caplog.text


async def test_a_challenge_we_do_not_know_lets_nobody_in() -> None:
    def pool(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ChallengeName": "SMS_MFA", "Session": "s"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(pool))
    identity = CognitoIdentity(http, "ap-southeast-2", "client")
    with pytest.raises(IdentityError):
        await identity.sign_in(ADA["email"], SecretStr(PASSWORD), "123456")
