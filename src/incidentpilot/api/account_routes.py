"""Routes for accounts: sign-up, sign-in, history, deletion (ADR-0038).

The session is an opaque token in a ``__Host-`` cookie that scripts cannot read and other sites
cannot send with a POST. Answers never say whether an email address has an account.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from incidentpilot.api.accounts import (
    HISTORY,
    SESSION_LIFE,
    AccountService,
    HistoryEntry,
    SignUpPausedError,
)
from incidentpilot.api.limits import VISITOR
from incidentpilot.api.paging import Before, link_next
from incidentpilot.api.problems import ProblemError, problem_responses
from incidentpilot.domain.accounts import Account
from incidentpilot.domain.ports.identity import (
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


class Confirm(EmailOnly):
    code: Code


class ResetPassword(Confirm):
    password: NewPassword


class DeleteAccount(_Body):
    password: Password


class ListedRun(_Body):
    run_id: UUID


class AccountView(BaseModel):
    email: str


def get_accounts(request: Request) -> AccountService:
    service: AccountService | None = getattr(request.app.state, "accounts", None)
    if service is None:
        raise ProblemError(404, "accounts-disabled", "There are no accounts on this server", None)
    return service


Accounts = Annotated[AccountService, Depends(get_accounts)]
Visitor = Annotated[str | None, Header(alias=VISITOR, include_in_schema=False)]
Session = Annotated[str | None, Cookie(alias=SESSION_COOKIE, include_in_schema=False)]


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
    body: SignIn, accounts: Accounts, response: Response, visitor: Visitor = None
) -> AccountView:
    with identity_problems():
        account, token = await accounts.sign_in(visitor or "unknown", body.email, body.password)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_LIFE.total_seconds()),
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return AccountView(email=account.email)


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
async def account(person: SignedIn) -> AccountView:
    return AccountView(email=person.email)


@router.get("/account/runs", responses=problem_responses(401, 404, 422))
async def history(
    person: SignedIn,
    accounts: Accounts,
    request: Request,
    response: Response,
    before: Before = None,
    limit: Annotated[int, Query(ge=1, le=100)] = HISTORY,
) -> list[HistoryEntry]:
    """The demos this person started, newest first. The ``Link`` header has the next page."""
    entries, older = await accounts.history(person, limit, before)
    link_next(request, response, older)
    return entries


@router.post(
    "/account/runs/remove",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 404, 422),
)
async def remove_run(body: ListedRun, person: SignedIn, accounts: Accounts) -> None:
    """Take a run off this person's history (ADR-0058). ``/account/runs/restore`` undoes it."""
    _known(await accounts.remove_run(person, body.run_id))


@router.post(
    "/account/runs/restore",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 404, 422),
)
async def restore_run(body: ListedRun, person: SignedIn, accounts: Accounts) -> None:
    """Put a removed run back where it was in the history."""
    _known(await accounts.restore_run(person, body.run_id))


def _known(found: bool) -> None:
    if not found:
        raise ProblemError(404, "run-not-listed", "This run is not in your history", None)


@router.post(
    "/account/delete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**PROBLEMS, **problem_responses(401)},
)
async def delete_account(
    body: DeleteAccount,
    person: SignedIn,
    accounts: Accounts,
    response: Response,
    visitor: Visitor = None,
) -> None:
    """Delete the account, its history and the runs in it. Needs the password again."""
    with identity_problems():
        await accounts.delete(visitor or "unknown", person, body.password)
    _forget_cookie(response)


def _forget_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax")
