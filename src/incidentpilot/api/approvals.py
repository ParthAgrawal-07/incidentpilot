"""Human approval of a proposed fix (IP-16): the only path from a fix to a branch or PR.

A run whose fix passed its tests in the sandbox waits in WAITING_APPROVAL. A person with the
approval token (or, with an access list, an approver's own key, ADR-0048) calls
``POST /v1/runs/{id}/approve`` or ``/reject``. Approving re-applies the
tested diff to the code as it is now and opens a branch (and a pull request where GitHub is
configured) through the ChangeRequestPort; nothing is ever merged. Either decision ends the
run, with the decision, who made it and when stored on the run.

No agent can reach this code: agents only return step results, and an import-linter contract
keeps ``incidentpilot.agents`` from importing the change-request adapters.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import uuid4

from pydantic import ValidationError

from incidentpilot.domain.fix import (
    Approval,
    ChangeRequest,
    ChangeRequestInput,
    Decision,
    FixProposal,
    PatchError,
    apply_patch,
)
from incidentpilot.domain.ports.change_request import ChangeRequestPort
from incidentpilot.domain.ports.clock import Clock
from incidentpilot.domain.ports.codebase import CodebasePort
from incidentpilot.domain.ports.idempotency import IdempotencyStore
from incidentpilot.domain.ports.state_store import StateStore
from incidentpilot.domain.run import Run, RunStatus

logger = logging.getLogger(__name__)

DECISION_TTL_S = 7 * 24 * 3600.0
"""How long the claim on a run's decision is kept (it only guards concurrent requests)."""


@dataclass(frozen=True)
class FixReview:
    """What approving a fix needs: the code it applies to, and where approved fixes go."""

    codebase: CodebasePort
    change_requests: ChangeRequestPort


class NotWaitingError(Exception):
    """The run is not waiting for a decision (never was, or someone already decided)."""


class FixesDisabledError(Exception):
    """Approving needs a codebase and a change-request adapter, and none is configured."""


class ChangeRequestFailedError(Exception):
    """The approved fix could not be put on a branch; the run keeps waiting."""


async def decide(
    run: Run,
    decision: Decision,
    approver: str,
    comment: str | None,
    *,
    store: StateStore,
    idempotency: IdempotencyStore,
    clock: Clock,
    fixes: FixReview | None,
) -> Run:
    """Record a person's decision on the run's proposed fix and end the run.

    Only one decision per run is ever accepted, also across API processes: the first request
    claims the run in the idempotency store. When approving fails (the code moved since the
    fix was tested, or the forge is down), the claim is released so it can be tried again.
    """
    step_id = run.approval_step()
    if run.status is not RunStatus.WAITING_APPROVAL or step_id is None:
        msg = f"run {run.id} is {run.status}, not waiting for a decision on a fix"
        raise NotWaitingError(msg)
    if decision is Decision.APPROVED and fixes is None:
        msg = "approving fixes is not configured on this server"
        raise FixesDisabledError(msg)
    key = f"approval:{run.id}"
    claim = f"{decision} {uuid4()}"
    if await idempotency.remember(key, claim, DECISION_TTL_S) is not None:
        msg = f"a decision on run {run.id} was already made or is being made"
        raise NotWaitingError(msg)
    try:
        change: ChangeRequest | None = None
        if decision is Decision.APPROVED and fixes is not None:
            change = await _open_change_request(run, step_id, approver, comment, fixes)
        approval = Approval(
            decision=decision,
            approver=approver,
            comment=comment,
            decided_at=clock.now(),
            step_id=step_id,
            change_request=change,
        )
        decided = run.decide(approval)
        await store.save_run(decided)
    except BaseException:
        await idempotency.forget(key, claim)
        raise
    logger.info("run %s: fix %s by %s", run.id, decision, approver)
    return decided


async def _open_change_request(
    run: Run, step_id: str, approver: str, comment: str | None, fixes: FixReview
) -> ChangeRequest:
    output = run.steps[step_id].output
    try:
        proposal = FixProposal.model_validate(output.get("proposal"))
    except ValidationError as exc:
        msg = f"step {step_id} has no readable fix proposal"
        raise ChangeRequestFailedError(msg) from exc
    workspace = await fixes.codebase.workspace(proposal.service)
    if workspace is None:
        msg = f"no code found for service {proposal.service!r}"
        raise ChangeRequestFailedError(msg)
    if output.get("tested_digest") != workspace.digest(proposal.diff):
        msg = (
            "the code changed since the fix was tested or its snapshot is missing; "
            "retest before approval"
        )
        raise ChangeRequestFailedError(msg)
    try:
        patched, changed = apply_patch(workspace.files, proposal.diff, workspace.editable)
    except PatchError as exc:
        msg = f"the code changed since the fix was tested, so it no longer applies: {exc}"
        raise ChangeRequestFailedError(msg) from exc
    request = ChangeRequestInput(
        run_id=run.id,
        proposal=proposal,
        tested_digest=workspace.digest(proposal.diff),
        approver=approver,
        comment=comment,
        base_files={path: workspace.files[path] for path in changed if path in workspace.files},
        patched_files={path: patched[path] for path in changed},
    )
    try:
        return await fixes.change_requests.open(request)
    except Exception as exc:
        logger.exception("run %s: opening the change request failed", run.id)
        msg = f"could not open the change request: {type(exc).__name__}"
        raise ChangeRequestFailedError(msg) from exc
