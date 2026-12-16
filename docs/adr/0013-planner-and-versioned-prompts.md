# ADR-0013: The planner proposes, the domain decides, and prompts are versioned files

- **Status:** accepted
- **Date:** 2026-12-16
- **Story:** IP-12 (planner agent)

## Context
Every investigation starts from an alert. Which evidence to gather first depends on the
alerting service, the services it calls, and the alert itself, so a fixed script wastes steps.
An LLM can propose a good plan, but its output can be wrong in ways that would break a run: a
cycle, a step kind no agent handles, a service that does not exist, or more steps than the
budget allows (ADR-0008). A run that never starts because the model misbehaved is worse than a
run with a plain plan.

Prompts also change over time. To compare runs (and the benchmark, ADR-0006) we need to know
exactly which wording produced which plan.

## Decision
- **The model proposes a `PlanSpec`; the domain checks it.** `domain.plan.build_graph` turns a
  plan into a `TaskGraph` only when every step has a valid id, a known kind (`logs`,
  `metrics`, `code`, each handled by `<kind>_agent`), a service from the catalog or the
  alerting service, the plan fits `max_steps`, and the steps form a DAG. Otherwise it raises
  `PlanError` with a message written for the model to read.
- **One retry, then a default plan.** The planner sends the rejected plan back with the
  error and asks for a corrected one. If that is also rejected, or the model call fails, it
  uses `domain.plan.default_plan`: metrics and logs of the alerting service, its recent code
  changes (after both), then metrics and logs of each service it calls, trimmed to the
  budget. A failed model call is not retried here, because the LLM client already retries
  and falls back between models (ADR-0011).
- **The service catalog is configuration.** `config/services.yaml` lists each service, what it
  calls and where its code is. `adapters.catalog.load_service_catalog` turns it into the
  domain's `ServiceCatalog`, which refuses unknown or circular-to-itself dependencies.
- **Prompts are versioned files.** `src/incidentpilot/prompts/<name>/v<N>.md` ships with the
  package. `PromptRegistry` loads the newest version, or a pinned one. A change in wording is
  a new file, never an edit. Every `Plan` carries its prompt (`planner/v1`), and
  `Plan.start_run` records it in `Run.prompts` and charges the planning tokens and cost to the
  run.
- **The planner reports how the plan was made.** `Plan.source` is `model`, `retry` or
  `fallback`, and `Plan.problems` lists why earlier plans were rejected, so a report and the
  benchmark can tell a model plan from the safety net.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Fixed plan for every alert | Simple, no model call | Wastes steps on unrelated services, misses useful neighbours | The story asks for planned investigations |
| Trust the model's plan | One call | A bad plan breaks or stalls the run | The domain must guarantee a valid DAG |
| Retry until valid | More chances | Unbounded cost and time | One retry gets most fixable mistakes; the default plan covers the rest |
| Enum of kinds in the response schema | The model sees the choices | An unknown kind becomes an unreadable parse error instead of a clear retry message | Kinds are listed in the prompt and checked by the domain |
| Prompts as Python strings | No file loading | Edits are hard to review and version | Files are reviewed like code and named by version |

## Consequences
- An alert always produces a valid graph, at the cost of one or two model calls.
- Adding a step kind means a new agent (IP-13), a new `StepKind` value and a new prompt
  version that mentions it.
- The default plan depends on an accurate catalog. A service missing from it gets only its
  own metrics, logs and code steps.
