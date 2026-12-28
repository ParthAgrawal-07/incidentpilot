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


class CodeNeededError(IdentityError):
    """The right password, but this account also needs a code from an authenticator app."""


class WrongCodeError(IdentityError):
    """The emailed code, or the authenticator app's, is wrong or too old."""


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

    async def sign_in(self, email: str, password: SecretStr, code: str | None = None) -> Account:
        """``code`` is the authenticator app's, for people who use one (ADR-0061)."""
        ...

    async def forgot_password(self, email: str) -> None:
        """Email a reset code. Silent when there is no such account."""
        ...

    async def reset_password(self, email: str, code: str, password: SecretStr) -> None: ...

    async def begin_two_factor(self, email: str, password: SecretStr) -> str:
        """A new key for the person's authenticator app. Nothing changes until ``finish``."""
        ...

    async def finish_two_factor(self, email: str, password: SecretStr, code: str) -> None:
        """Ask for a code from now on. The first ``code`` proves that the app has the key."""
        ...

    async def stop_two_factor(self, email: str, password: SecretStr, code: str) -> None: ...

    async def delete(self, email: str, password: SecretStr, code: str | None = None) -> Account:
        """Delete the person from the provider; the password proves it is them."""
        ...
