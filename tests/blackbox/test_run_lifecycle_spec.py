"""Black-box: the run lifecycle, tested from the IP-6 and IP-16 acceptance criteria alone.

The expected table is written from the stories, not read from the code: a run goes PENDING to
RUNNING; RUNNING may wait for approval or end SUCCEEDED, FAILED or PARTIAL. IP-16 tests the fix
in the sandbox before the run waits, so a person's decision only ends the run: WAITING_APPROVAL
ends SUCCEEDED or PARTIAL (a rejected fix never undoes the diagnosis); the end states are final.
Technique: state-transition table (every pair of states is one test case).
"""

from itertools import product

import pytest

from incidentpilot.domain.graph import Step, TaskGraph
from incidentpilot.domain.run import InvalidRunTransitionError, Run, RunStatus
from tests.conftest import FROZEN_NOW

PEND, RUN, WAIT, OK, FAIL, PART = (
    RunStatus.PENDING,
    RunStatus.RUNNING,
    RunStatus.WAITING_APPROVAL,
    RunStatus.SUCCEEDED,
    RunStatus.FAILED,
    RunStatus.PARTIAL,
)
SPEC_ALLOWED = {
    (PEND, RUN),
    (RUN, WAIT),
    (RUN, OK),
    (RUN, FAIL),
    (RUN, PART),
    (WAIT, OK),
    (WAIT, PART),
}
ALL_PAIRS = list(product(RunStatus, RunStatus))


def _run(status: RunStatus) -> Run:
    run = Run.create(TaskGraph.of(Step(id="only", action="x")), created_at=FROZEN_NOW)
    return run.model_copy(update={"status": status})


@pytest.mark.parametrize(("source", "target"), sorted(SPEC_ALLOWED))
def test_allowed_move_changes_status_only(source: RunStatus, target: RunStatus) -> None:
    before = _run(source)
    after = before.move_to(target)
    assert after.status is target
    assert after.model_dump(exclude={"status"}) == before.model_dump(exclude={"status"})


@pytest.mark.parametrize(
    ("source", "target"), [pair for pair in ALL_PAIRS if pair not in SPEC_ALLOWED]
)
def test_forbidden_move_is_refused_and_names_both_states(
    source: RunStatus, target: RunStatus
) -> None:
    run = _run(source)
    with pytest.raises(InvalidRunTransitionError) as err:
        run.move_to(target)
    assert str(source) in str(err.value)
    assert str(target) in str(err.value)
    assert str(run.id) in str(err.value)


@pytest.mark.parametrize("status", [OK, FAIL, PART])
def test_end_states_are_final(status: RunStatus) -> None:
    run = _run(status)
    assert run.is_terminal
    assert not any(run.can_move_to(target) for target in RunStatus)


@pytest.mark.parametrize("status", [PEND, RUN, WAIT])
def test_other_states_are_not_final(status: RunStatus) -> None:
    assert not _run(status).is_terminal
