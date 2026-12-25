"""CognitoIdentity: Amazon Cognito user pools over HTTPS (ADR-0038).

These are Cognito's public client operations: they need the app client's id but no AWS
credentials, so the VM still has no AWS role. Tokens are used once and dropped; the API keeps
its own sessions.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
from pydantic import SecretStr

from incidentpilot.adapters.circuit_breaker import CircuitBreaker
from incidentpilot.domain.accounts import Account
from incidentpilot.domain.ports.identity import (
    IdentityError,
    NotConfirmedError,
    TooManyAttemptsError,
    WeakPasswordError,
    WrongCodeError,
    WrongCredentialsError,
)

logger = logging.getLogger(__name__)

_ERRORS: dict[str, type[IdentityError]] = {
    "NotAuthorizedException": WrongCredentialsError,
    "UserNotFoundException": WrongCredentialsError,
    "UserNotConfirmedException": NotConfirmedError,
    "CodeMismatchException": WrongCodeError,
    "ExpiredCodeException": WrongCodeError,
    "InvalidPasswordException": WeakPasswordError,
    "TooManyRequestsException": TooManyAttemptsError,
    "TooManyFailedAttemptsException": TooManyAttemptsError,
    "LimitExceededException": TooManyAttemptsError,
}


_EXPECTED = ("UsernameExistsException", "InvalidParameterException")
"""Answers about an address that is known, or not, which callers must not see."""


class CognitoIdentity:
    def __init__(
        self,
        http: httpx.AsyncClient,
        region: str,
        client_id: str,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._url = f"https://cognito-idp.{region}.amazonaws.com/"
        self._client_id = client_id
        self._breaker = CircuitBreaker("cognito", monotonic=monotonic)

    async def _call(self, operation: str, body: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{operation}",
        }
        if not self._breaker.allow():
            raise IdentityError
        try:
            response = await self._http.post(self._url, json=body, headers=headers)
            answer: dict[str, Any] = response.json() if response.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("cognito %s failed: %s", operation, type(exc).__name__)
            self._breaker.failed()
            raise IdentityError from None
        if response.is_server_error:
            self._breaker.failed()
        else:
            self._breaker.succeeded()
        if response.is_success:
            return answer
        kind = str(answer.get("__type", "")).rpartition("#")[2]
        if kind not in _ERRORS and kind not in _EXPECTED:
            logger.warning("cognito %s answered %d %s", operation, response.status_code, kind)
        raise _ERRORS.get(kind, IdentityError)(kind)

    async def sign_up(self, email: str, password: SecretStr) -> None:
        body = {
            "ClientId": self._client_id,
            "Username": email,
            "Password": password.get_secret_value(),
            "UserAttributes": [{"Name": "email", "Value": email}],
        }
        try:
            await self._call("SignUp", body)
        except TooManyAttemptsError:
            # Seen live: the person was created, but their first code was not sent.
            await self.resend_code(email)
        except IdentityError as exc:
            if str(exc) != "UsernameExistsException":
                raise
            # Someone who never confirmed and tries again needs a code. Confirmed people get none.
            await self.resend_code(email)

    async def confirm(self, email: str, code: str) -> None:
        body = {"ClientId": self._client_id, "Username": email, "ConfirmationCode": code}
        try:
            await self._call("ConfirmSignUp", body)
        except WrongCredentialsError:  # no such person, or confirmed before
            raise WrongCodeError from None

    async def resend_code(self, email: str) -> None:
        body = {"ClientId": self._client_id, "Username": email}
        try:
            await self._call("ResendConfirmationCode", body)
        except TooManyAttemptsError:
            raise
        except IdentityError as exc:
            if str(exc) not in ("UserNotFoundException", "InvalidParameterException"):
                raise

    async def _token(self, email: str, password: SecretStr) -> str:
        body = {
            "ClientId": self._client_id,
            "AuthFlow": "USER_PASSWORD_AUTH",
            "AuthParameters": {"USERNAME": email, "PASSWORD": password.get_secret_value()},
        }
        result = (await self._call("InitiateAuth", body)).get("AuthenticationResult")
        if not result:  # a challenge this client does not offer, such as MFA
            raise IdentityError
        return str(result["AccessToken"])

    async def _account(self, token: str) -> Account:
        person = await self._call("GetUser", {"AccessToken": token})
        attributes = {item["Name"]: item["Value"] for item in person["UserAttributes"]}
        return Account(id=UUID(attributes["sub"]), email=attributes["email"])

    async def sign_in(self, email: str, password: SecretStr) -> Account:
        return await self._account(await self._token(email, password))

    async def forgot_password(self, email: str) -> None:
        body = {"ClientId": self._client_id, "Username": email}
        try:
            await self._call("ForgotPassword", body)
        except TooManyAttemptsError:
            raise
        except IdentityError as exc:
            if str(exc) not in ("UserNotFoundException", "InvalidParameterException"):
                raise

    async def reset_password(self, email: str, code: str, password: SecretStr) -> None:
        body = {
            "ClientId": self._client_id,
            "Username": email,
            "ConfirmationCode": code,
            "Password": password.get_secret_value(),
        }
        try:
            await self._call("ConfirmForgotPassword", body)
        except WrongCredentialsError:
            raise WrongCodeError from None

    async def delete(self, email: str, password: SecretStr) -> Account:
        token = await self._token(email, password)
        account = await self._account(token)
        await self._call("DeleteUser", {"AccessToken": token})
        return account
