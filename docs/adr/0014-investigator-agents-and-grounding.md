# ADR-0014: Investigator agents share one template, and only grounded claims become findings

- **Status:** accepted
- **Date:** 2026-12-16
- **Story:** IP-13 (logs, metrics and code agents)

## Context
The planner (ADR-0013) produces `logs`, `metrics` and `code` steps. Each needs an agent that
gathers evidence with tools (ADR-0012), asks the model what it means, and returns findings.
The three differ only in which tools they call and how. Everything else must be the same for
all of them: which tools they may touch, what is charged to the budget (ADR-0008), what is
published as events (ADR-0009), and above all FR-5: a finding must rest on evidence a tool
actually returned. A model can invent a citation id, cite nothing, or misread one; a report
built on such a claim would be wrong while looking sourced.

## Decision
- **Template Method.** `agents.base.InvestigatorAgent.__call__` is final and fixes the order:
  read the task from the step's inputs, `gather` (the only abstract hook), ask the model once
  (task `SUMMARIZE`, reply shaped as `AgentReport`), ground the claims, return a `StepResult`.
  `LogsAgent`, `MetricsAgent` and `CodeAgent` only declare their tools and implement `gather`.
- **Each agent has an allow-list of tools.** `gather` reaches tools only through `ToolCalls`,
  which refuses any other tool with `ToolNotAllowedError` (not retried: it is a bug) and
  publishes a `ToolCalled` event for every call, with the item count, `truncated`, or the
  error.
- **Tool failures are data, unless all of them failed.** A failed call is recorded and the
  agent goes on with what it has. If every call failed the first error is raised, so the
  scheduler retries the step. If the tools returned nothing, the step succeeds with a "no
  evidence" summary and no model call.
- **Grounding is a domain rule.** `domain.grounding.ground_claims` keeps a claim only when
  it cites at least one evidence id and every id it cites was returned by a tool in this
  step. A claim with any unknown id is dropped whole rather than trimmed, because the model
  wrote it from something it did not see. Each dropped claim is logged at WARNING and
  published as `ClaimDropped`. Unknown categories become empty, and the service defaults to
  the step's service.
- **The model call goes through `BudgetedLLMClient`**, so its tokens and cost are charged to
  the run, and a run out of tokens stops before the call.
- **Bounded input.** The time window is 15 minutes before the alert to 10 minutes after it
  (or now, if sooner). At most 60 evidence items are shown to the model. The code agent opens
  the diffs of the three newest commits before the alert. Each agent's prompt is a versioned
  file (`prompts/<kind>/v1.md`), and `StepResult.output["prompt"]` records the one used.
- **`AgentRegistry`** maps each action (`logs_agent`, `metrics_agent`, `code_agent`) to its
  agent; `investigator_registry(deps)` builds all three for the scheduler.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| One free-form agent that picks its own tools | Flexible | Unbounded calls and cost, hard to test, can wander off the step | Steps already say what to look at |
| Trim unknown ids from a claim and keep it | Keeps more claims | The claim may rest only on the invented id | Dropping is the safe reading of FR-5 |
| Ask the model again when a claim is dropped | Might recover a claim | Doubles cost for little gain | The critic (IP-15) reviews findings later |
| Separate base class per tool family | Less shared code per agent | Rules (budget, events, grounding) would be repeated | One template keeps them in one place |

## Consequences
- Adding an agent means a `StepKind`, a subclass with its tools and `gather`, and a prompt.
- The dropped-claim count in each step's output and the `ClaimDropped` events show how often a
  model invents evidence, per prompt version.
- Agents cannot follow leads beyond their fixed queries; a later story can add a second round
  if the benchmark shows it is needed.
