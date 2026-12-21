"""Access checks and audit records for the API's routes (ADR-0048).

With an access list, a route that changes something needs a key whose role allows it: a
missing or unknown key is a 401, a known key without the role a 403, and both are written to
the audit log. Without an access list the API behaves as before (starting runs is open, fixes
need the shared approval token) and the audit log still records who did what.
"""

from __future__ import annotations

import logging

from incidentpilot.api.problems import ProblemError
from incidentpilot.api.service import RunService
from incidentpilot.domain.access import AccessList, Action, Member
from incidentpilot.domain.audit import ANONYMOUS, AuditEvent, Outcome

logger = logging.getLogger(__name__)

UNKNOWN_KEY = "unknown key"
"""The actor of a request whose key is not in the access list."""


def bearer(authorization: str | None) -> str | None:
    """The token of an ``Authorization: Bearer <token>`` header, or None."""
    if authorization is None:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


async def audit(
    svc: RunService,
    action: Action | str,
    outcome: Outcome,
    *,
    member: Member | None = None,
    actor: str | None = None,
    target: str | None = None,
    detail: str | None = None,
) -> None:
    """Record one event. A failing audit store is logged loudly but never fails the request,
    since what it records (a saved run, a decision) has already happened."""
    if svc.audit is None:
        return
    event = AuditEvent(
        at=svc.clock.now(),
        actor=member.name if member is not None else (actor or ANONYMOUS),
        role=member.role.value if member is not None else None,
        team=member.team if member is not None else None,
        action=str(action),
        target=target,
        outcome=outcome,
        detail=detail[:500] if detail else None,
    )
    try:
        await svc.audit.record(event)
    except Exception:
        logger.exception("could not write the audit event %s %s", event.action, event.id)


async def require(
    svc: RunService,
    access: AccessList | None,
    authorization: str | None,
    action: Action,
    target: str | None = None,
) -> Member | None:
    """The member allowed to take ``action``; None when no access list is configured.

    Raises a 401 problem for a missing or unknown key and a 403 for a role that is too low,
    after recording the refusal.
    """
    if access is None:
        return None
    return await member_for(svc, access, authorization, action, target)


async def member_for(
    svc: RunService,
    access: AccessList,
    authorization: str | None,
    action: Action,
    target: str | None = None,
) -> Member:
    """Like ``require`` when an access list is configured: the member, or a 401 or 403."""
    member = access.member(bearer(authorization))
    if member is None:
        await audit(
            svc,
            action,
            Outcome.DENIED,
            actor=ANONYMOUS if bearer(authorization) is None else UNKNOWN_KEY,
            target=target,
            detail="no key" if bearer(authorization) is None else "key not in the access list",
        )
        raise ProblemError(
            401,
            "unauthorized",
            "Missing or unknown access key",
            "send your access key as Authorization: Bearer <key>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not member.can(action):
        await audit(
            svc,
            action,
            Outcome.DENIED,
            member=member,
            target=target,
            detail=f"role {member.role} may not {action}",
        )
        raise ProblemError(
            403,
            "forbidden",
            "Your role does not allow this",
            f"{member.name} is a {member.role}; {action} needs a higher role",
        )
    return member
