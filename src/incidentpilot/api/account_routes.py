"""Routes for accounts: sign-up, sign-in, history, deletion (ADR-0038).

The session is an opaque token in a ``__Host-`` cookie that scripts cannot read and other sites
cannot send with a POST. Answers never say whether an email address has an account.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Self
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, Header, Query, Request, Response, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

from incidentpilot.api.accounts import (
    HISTORY,
    SESSION_LIFE,
    AccountService,
    HistoryEntry,
    SignUpPausedError,
    TwoFactorOffError,
)
from incidentpilot.api.limits import VISITOR
from incidentpilot.api.paging import Before, link_next
from incidentpilot.api.problems import ProblemError, problem_responses
from incidentpilot.domain.accounts import Account, Device
from incidentpilot.domain.ports.identity import (
    CodeNeededError,
    IdentityError,
    NotConfirmedError,
    TooManyAttemptsError,
    WeakPasswordError,
    WrongCodeError,
    WrongCredentialsError,
)

SESSION_COOKIE = "__Host-incidentpilot"

Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]
Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{6}$")]
NewPassword = Annotated[SecretStr, Field(min_length=10, max_length=128)]
Password = Annotated[SecretStr, Field(min_length=1, max_length=128)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmailOnly(_Body):
    email: Email


class SignUp(EmailOnly):
    password: NewPassword


class SignIn(EmailOnly):
    password: Password
    code: Code | None = None


class Confirm(EmailOnly):
    code: Code


class ResetPassword(Confirm):
    password: NewPassword


class DeleteAccount(_Body):
    password: Password
    code: Code | None = None


class PasswordOnly(_Body):
    password: Password


class PasswordAndCode(PasswordOnly):
    code: Code


class AppKey(BaseModel):
    key: str = Field(description="For typing into an authenticator app.")
    uri: str = Field(description="The same key as an otpauth address, for a QR code.")


class ListedRuns(_Body):
    """One run or several. The proxy lets 2 KB through, which is room for 40."""

    run_id: UUID | None = None
    run_ids: list[UUID] = Field(default=[], max_length=40)

    @model_validator(mode="after")
    def _names_a_run(self) -> Self:
        if not self.ids():
            msg = "name at least one run"
            raise ValueError(msg)
        return self

    def ids(self) -> set[UUID]:
        return {*self.run_ids, *([self.run_id] if self.run_id else [])}


class ListedDevice(_Body):
    device_id: UUID


class AccountView(BaseModel):
    email: str
    two_factor: bool = False
    two_factor_offered: bool = False


def get_accounts(request: Request) -> AccountService:
    service: AccountService | None = getattr(request.app.state, "accounts", None)
    if service is None:
        raise ProblemError(404, "accounts-disabled", "There are no accounts on this server", None)
    return service


Accounts = Annotated[AccountService, Depends(get_accounts)]
Visitor = Annotated[str | None, Header(alias=VISITOR, include_in_schema=False)]
Session = Annotated[str | None, Cookie(alias=SESSION_COOKIE, include_in_schema=False)]
UserAgent = Annotated[str | None, Header(include_in_schema=False)]


async def current_account(accounts: Accounts, session: Session = None) -> Account:
    account = await accounts.account(session)
    if account is None:
        raise ProblemError(401, "signed-out", "You are not signed in", None)
    return account


SignedIn = Annotated[Account, Depends(current_account)]


def private(response: Response) -> None:
    """Nothing here may be kept by a cache between the visitor and the server."""
    response.headers["Cache-Control"] = "private, no-store"


@contextmanager
def identity_problems() -> Iterator[None]:
    try:
        yield
    except WrongCredentialsError as exc:
        raise ProblemError(401, "wrong-credentials", "Wrong email or password") from exc
    except NotConfirmedError as exc:
        raise ProblemError(403, "not-confirmed", "Confirm your email address first") from exc
    except CodeNeededError as exc:
        raise ProblemError(
            403, "code-needed", "Enter the code from your authenticator app"
        ) from exc
    except WrongCodeError as exc:
        raise ProblemError(422, "wrong-code", "This code is wrong or too old") from exc
    except WeakPasswordError as exc:
        raise ProblemError(422, "weak-password", "Choose a different password") from exc
    except TooManyAttemptsError as exc:
        raise ProblemError(
            429, "too-many-attempts", "Too many attempts", "wait 15 minutes, then try again"
        ) from exc
    except IdentityError as exc:
        raise ProblemError(
            503, "sign-in-unavailable", "Accounts are not available right now", "try again shortly"
        ) from exc


router = APIRouter(prefix="/v1", tags=["accounts"], dependencies=[Depends(private)])
PROBLEMS = problem_responses(404, 422, 429, 503)


@router.post("/auth/signup", status_code=status.HTTP_202_ACCEPTED, responses=PROBLEMS)
async def sign_up(body: SignUp, accounts: Accounts, visitor: Visitor = None) -> None:
    """Email a confirmation code. The answer is the same when the address has an account."""
    try:
        with identity_problems():
            await accounts.sign_up(visitor or "unknown", body.email, body.password)
    except SignUpPausedError as exc:
        raise ProblemError(503, "sign-up-paused", "New accounts are paused for now") from exc


@router.post("/auth/confirm", status_code=status.HTTP_204_NO_CONTENT, responses=PROBLEMS)
async def confirm(body: Confirm, accounts: Accounts, visitor: Visitor = None) -> None:
    with identity_problems():
        await accounts.confirm(visitor or "unknown", body.email, body.code)


@router.post("/auth/resend", status_code=status.HTTP_202_ACCEPTED, responses=PROBLEMS)
async def resend(body: EmailOnly, accounts: Accounts, visitor: Visitor = None) -> None:
    with identity_problems():
        await accounts.resend_code(visitor or "unknown", body.email)


@router.post("/auth/login", responses={**PROBLEMS, **problem_responses(401, 403)})
async def sign_in(
    body: SignIn,
    accounts: Accounts,
    response: Response,
    visitor: Visitor = None,
    user_agent: UserAgent = None,
) -> AccountView:
    with identity_problems():
        account, token = await accounts.sign_in(
            visitor or "unknown", body.email, body.password, body.code, user_agent
        )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_LIFE.total_seconds()),
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return await _view(account, accounts)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, responses=PROBLEMS)
async def sign_out(accounts: Accounts, response: Response, session: Session = None) -> None:
    await accounts.sign_out(session)
    _forget_cookie(response)


@router.post("/auth/forgot", status_code=status.HTTP_202_ACCEPTED, responses=PROBLEMS)
async def forgot(body: EmailOnly, accounts: Accounts, visitor: Visitor = None) -> None:
    """Email a reset code. The answer is the same when there is no such account."""
    with identity_problems():
        await accounts.forgot_password(visitor or "unknown", body.email)


@router.post("/auth/reset", status_code=status.HTTP_204_NO_CONTENT, responses=PROBLEMS)
async def reset(body: ResetPassword, accounts: Accounts, visitor: Visitor = None) -> None:
    """Set a new password with the emailed code, and sign out everywhere."""
    with identity_problems():
        await accounts.reset_password(visitor or "unknown", body.email, body.code, body.password)


@router.get("/account", responses=problem_responses(401, 404))
async def account(person: SignedIn, accounts: Accounts) -> AccountView:
    return await _view(person, accounts)


async def _view(person: Account, accounts: AccountService) -> AccountView:
    offered = await accounts.offers_two_factor()
    return AccountView(email=person.email, two_factor=person.two_factor, two_factor_offered=offered)


@router.get("/account/devices", responses=problem_responses(401, 404))
async def devices(person: SignedIn, accounts: Accounts, session: Session = None) -> list[Device]:
    """Where this person is signed in, last used first (ADR-0068)."""
    return await accounts.devices(person, session)


@router.post(
    "/account/devices/remove",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 404, 422),
)
async def sign_out_device(body: ListedDevice, person: SignedIn, accounts: Accounts) -> None:
    """Sign one device out. Its next request is answered as if it had never signed in."""
    if not await accounts.sign_out_device(person, body.device_id):
        raise ProblemError(404, "device-not-listed", "This device is not signed in", None)


@router.post(
    "/account/devices/remove-others",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 404),
)
async def sign_out_others(person: SignedIn, accounts: Accounts, session: Session = None) -> None:
    """Sign out everywhere but here."""
    await accounts.sign_out_others(person, session)


TWO_FACTOR_PROBLEMS = {**PROBLEMS, **problem_responses(401, 403)}


@router.post("/account/two-factor/start", responses=TWO_FACTOR_PROBLEMS)
async def start_two_factor(
    body: PasswordOnly, person: SignedIn, accounts: Accounts, visitor: Visitor = None
) -> AppKey:
    """A key for an authenticator app (ADR-0061). ``finish`` turns it on."""
    try:
        with identity_problems():
            key = await accounts.begin_two_factor(visitor or "unknown", person, body.password)
    except TwoFactorOffError as exc:
        raise ProblemError(404, "two-factor-off", "Two-factor sign-in is not offered here") from exc
    label = quote(f"IncidentPilot:{person.email}")
    return AppKey(key=key, uri=f"otpauth://totp/{label}?secret={key}&issuer=IncidentPilot")


@router.post(
    "/account/two-factor/finish",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=TWO_FACTOR_PROBLEMS,
)
async def finish_two_factor(
    body: PasswordAndCode, person: SignedIn, accounts: Accounts, visitor: Visitor = None
) -> None:
    """Ask for a code at every sign-in from now on. ``code`` proves that the app has the key."""
    with identity_problems():
        await accounts.finish_two_factor(visitor or "unknown", person, body.password, body.code)


@router.post(
    "/account/two-factor/stop",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=TWO_FACTOR_PROBLEMS,
)
async def stop_two_factor(
    body: PasswordAndCode, person: SignedIn, accounts: Accounts, visitor: Visitor = None
) -> None:
    with identity_problems():
        await accounts.stop_two_factor(visitor or "unknown", person, body.password, body.code)


@router.get("/account/runs", responses=problem_responses(401, 404, 422))
async def history(
    person: SignedIn,
    accounts: Accounts,
    request: Request,
    response: Response,
    before: Before = None,
    limit: Annotated[int, Query(ge=1, le=100)] = HISTORY,
    preset: Annotated[
        str | None, Query(max_length=50, description="Only the demos of this failure.")
    ] = None,
) -> list[HistoryEntry]:
    """The demos this person started, newest first. The ``Link`` header has the next page."""
    entries, older = await accounts.history(person, limit, before, preset)
    link_next(request, response, older)
    return entries


@router.post(
    "/account/runs/remove",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 404, 422),
)
async def remove_runs(body: ListedRuns, person: SignedIn, accounts: Accounts) -> None:
    """Take runs off this person's history (ADR-0058). ``/account/runs/restore`` undoes it."""
    _known(await accounts.remove_runs(person, body.ids()))


@router.post(
    "/account/runs/restore",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 404, 422),
)
async def restore_runs(body: ListedRuns, person: SignedIn, accounts: Accounts) -> None:
    """Put removed runs back where they were in the history."""
    _known(await accounts.restore_runs(person, body.ids()))


def _known(found: bool) -> None:
    if not found:
        raise ProblemError(404, "run-not-listed", "This is not in your history", None)


@router.post(
    "/account/delete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**PROBLEMS, **problem_responses(401, 403)},
)
async def delete_account(
    body: DeleteAccount,
    person: SignedIn,
    accounts: Accounts,
    response: Response,
    visitor: Visitor = None,
) -> None:
    """Delete the account, its history and the runs in it. Needs the password again, and the
    code of someone who uses two factors."""
    with identity_problems():
        await accounts.delete(visitor or "unknown", person, body.password, body.code)
    _forget_cookie(response)


def _forget_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax")
