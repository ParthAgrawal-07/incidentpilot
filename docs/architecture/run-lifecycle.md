# Run lifecycle (UML state machine)

A run is one execution of a task graph for an incident (IP-6). This diagram is executable
documentation: `tests/unit/test_architecture_docs.py` reads the transitions below and fails if
they differ from `Run.can_move_to`.

```mermaid
stateDiagram-v2
    [*] --> PENDING : run created
    PENDING --> RUNNING : scheduler picks it up
    RUNNING --> WAITING_APPROVAL : tested fix proposed, human must decide
    RUNNING --> SUCCEEDED : every step succeeded
    RUNNING --> FAILED : no step succeeded
    RUNNING --> PARTIAL : some steps failed or budget ran out
    WAITING_APPROVAL --> SUCCEEDED : human decides, every step succeeded
    WAITING_APPROVAL --> PARTIAL : human decides, some steps failed
    SUCCEEDED --> [*]
    FAILED --> [*]
    PARTIAL --> [*]
```

`Run.outcome()` picks the terminal status from the step results: SUCCEEDED when every step
succeeded or was cancelled as unnecessary (early exit, ADR-0032), FAILED when none succeeded,
PARTIAL otherwise. A failed or skipped agent degrades the
report instead of blocking it (NFR-10). When a budget runs out the scheduler ends the run
PARTIAL (or FAILED if nothing succeeded) and records the limit in `Run.reason`.

When a step proposes a fix whose tests passed in the sandbox (IP-16), the run waits in
WAITING_APPROVAL instead of ending. `POST /v1/runs/{id}/approve` or `/reject` records the
person's decision (`Run.decide`) and ends the run with the status its steps call for. A
rejection never fails the run: the diagnosis stands whether or not the fix is wanted. See
[fix and approval](fix-and-approval.md).

Each step inside a run has its own, simpler status:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> pending
    pending --> running : dependencies succeeded (a join step: finished)
    running --> running : retry after a failed attempt
    running --> succeeded
    running --> failed : attempts used up or timed out
    pending --> skipped : a dependency failed or the budget ran out
    pending --> cancelled : another step's result made it unnecessary
    running --> cancelled : another step's result made it unnecessary
    succeeded --> [*]
    failed --> [*]
    skipped --> [*]
    cancelled --> [*]
```

A *join* step (the critic) starts once its dependencies have finished, whether they
succeeded, failed or were skipped. A step's handler may also add steps to the running graph
(`StepResult.new_steps`); they start pending, and the run's outcome counts them like any other
step. It may also name steps it makes unnecessary (`StepResult.cancel`): with the
`parallel_early_exit` optimization the early critic does this once it confirms a cause, and
the scheduler cancels those steps, stopping any that are running (ADR-0032).
