"""Identity port: sign-up, email codes and password checks, done by someone else (ADR-0038)."""

from typing import Protocol

from pydantic import SecretStr

from incidentpilot.domain.accounts import Account


class IdentityError(Exception):
    """The provider could not answer."""


class WrongCredentialsError(IdentityError):
    """Wrong email or password. Never says which."""


class NotConfirmedError(IdentityError):
    """The right password, but the email address was never confirmed."""


class WrongCodeError(IdentityError):
    """The emailed code is wrong or too old."""


class WeakPasswordError(IdentityError):
    """The provider's password rules refuse this password."""


class TooManyAttemptsError(IdentityError):
    """The provider or this server wants the person to wait."""


class IdentityProvider(Protocol):
    async def sign_up(self, email: str, password: SecretStr) -> None:
        """Create an unconfirmed account and email a code. Silent when the email is taken."""
        ...

    async def confirm(self, email: str, code: str) -> None: ...

    async def resend_code(self, email: str) -> None: ...

    async def sign_in(self, email: str, password: SecretStr) -> Account: ...

    async def forgot_password(self, email: str) -> None:
        """Email a reset code. Silent when there is no such account."""
        ...

    async def reset_password(self, email: str, code: str, password: SecretStr) -> None: ...

    async def delete(self, email: str, password: SecretStr) -> Account:
        """Delete the person from the provider; the password proves it is them."""
        ...
