# ADR-0021: Benchmark design: 54 scenarios, two systems, three repeats

- **Status:** accepted
- **Date:** 2026-12-17
- **Story:** IP-19

## Context
The product goal is a median diagnosis under 60 seconds on 50+ injected incidents, and the
claim worth testing is that a planner, specialist investigators and a critic beat one model
with every tool. ADR-0006 gave us 10 scenarios with ground truth and a runner that fires their
alerts. We need more scenarios, a second system to compare against, and a scorer both share.

## Decision
- **54 scenarios, generated and committed.** `benchmark/generate.py` keeps the 10 base
  scenarios and adds 44 variants from seven fault families (error rate, latency, slow query,
  memory leak, dependency timeout, bad config, service down) across services and intensities.
  A fixed seed picks each variant's warm-up (20, 45 or 90 s) and whether a mild *noise* fault
  (80 ms latency or 1% errors, both under every alert threshold) runs on an unrelated service.
  The output, `benchmark/scenarios.yaml`, is committed so every label can be reviewed, and
  `make bench-check` and a unit test fail if it drifts from the generator.
- **One injection, many diagnoses.** For each scenario the runner injects once, waits for the
  alert and then, while the fault is still active, diagnoses the alert with each system three
  times. 54 × 2 × 3 = 324 diagnoses take 54 injections, not 324.
- **Two systems, one scorer.** *multi-agent* is IncidentPilot through its HTTP API (planner,
  investigators, critic). *single-agent* is `SingleAgentBaseline`: one prompt that sees every
  tool, decides each turn whether to call tools or answer, and has no plan or critic. It uses
  the same LLMClient, ToolPort, guard and quoting, so only the structure differs.
- **Temperature 0.** Start the API with `INCIDENTPILOT_LLM_TEMPERATURE=0`
  (`FixedTemperatureLLM` forces it on every call); the baseline runs at 0 itself. The three
  repeats then show the variance that is left (provider non-determinism, timing of evidence).
- **Metrics.** A candidate is right when its service (or one the ground truth accepts) and its
  category both match. Top-1 uses the most confident distinct candidate, top-3 the first three.
  Evidence precision is cited evidence ids that exist in the run's store and back a claim the
  critic kept, over all cited ids; for the baseline, which has no critic, it is cited ids a
  tool actually returned. Time to diagnosis runs from the start of the diagnosis to the final
  report. Tokens and cost come from each system's own accounting. A failed or timed-out run
  counts as wrong and is not timed. Each metric is reported as mean ± standard deviation over
  the repeats.
- **Resumable, one scenario at a time.** Every diagnosis is appended to
  `benchmark/results/<name>.jsonl` as it finishes; a rerun skips scenarios whose diagnoses are
  all there. `--parallel` runs that many diagnoses at once while a fault is active; scenarios
  always run one by one, because they share one stack.

## Alternatives considered
| Option | Why not |
| --- | --- |
| Inject once per diagnosis | 324 injections at 2 to 4 minutes each is 10 to 20 hours |
| Run scenarios in parallel | They share one stack; two faults at once would mislabel both |
| Random scenarios at run time | Labels could not be reviewed and runs could not be compared |
| Score the claim text with an LLM judge | Adds a second model's errors; service plus category is checkable |
| The baseline as a LangGraph agent | IP-23 compares LangGraph separately; the baseline should differ only in structure |

## Limits
- The faults are synthetic and the four demo services are small, so the numbers say more about
  the relative value of the structure than about real production incidents.
- Families are unbalanced (more application faults than availability ones), so overall
  accuracy leans towards them. The JSON keeps every diagnosis for per-family breakdowns.
- Noise stays under the alert thresholds by design; real incidents often have two real faults.
- Diagnosing while the fault is active is how IncidentPilot is used, but later repeats see more
  minutes of evidence than the first. The repeat number is recorded so this can be checked.
- Temperature 0 on Groq is not fully deterministic; the spread over repeats shows how much.

## Consequences
- A full `make bench` needs the stack, a Groq key and a few hours; the nightly job (IP-20) runs
  a 15-scenario subset.
- `Report` now carries `evidence_quality`, so the API, the benchmark and the dashboards share
  one definition of evidence precision.
- Changing a template or the seed changes the scenario ids, so results from different
  generator versions should not be compared directly.
