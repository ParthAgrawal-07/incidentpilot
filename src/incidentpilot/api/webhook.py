"""Who may call the Alertmanager webhook: a shared secret, as a signature or a bearer token.

Alertmanager itself cannot sign a body; it can send ``Authorization: Bearer <secret>``
(``http_config.authorization``). Other senders (a proxy, a script) can sign the raw body:
``X-IncidentPilot-Signature: sha256=<hex HMAC-SHA256 of the body with the secret>``.
A request with a signature header is judged by the signature alone. Comparisons take
constant time.
"""

from __future__ import annotations

import hashlib
import hmac

from pydantic import SecretStr

SIGNATURE_HEADER = "X-IncidentPilot-Signature"


def sign(body: bytes, secret: SecretStr) -> str:
    """The signature header value for ``body``."""
    digest = hmac.new(secret.get_secret_value().encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def authorized(
    body: bytes, secret: SecretStr, *, signature: str | None, authorization: str | None
) -> bool:
    if signature is not None:
        return hmac.compare_digest(signature.strip().encode(), sign(body, secret).encode())
    return bearer_matches(authorization, secret)


def bearer_matches(authorization: str | None, secret: SecretStr) -> bool:
    """True when ``authorization`` is ``Bearer <secret>``, compared in constant time."""
    if authorization is None:
        return False
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    return hmac.compare_digest(token.strip().encode(), secret.get_secret_value().encode())
