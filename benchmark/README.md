# Benchmark: fault catalog with ground truth

`faults.yaml` lists 10 ways to break the demo, the alert each one must fire, and the true root
cause. `scenarios.yaml` grows them into 79 labelled scenarios, and `make bench` scores
IncidentPilot against single-agent and alert-only baselines on all of them (FR-8). Design notes:
[ADR-0006](../docs/adr/0006-benchmark-fault-catalog.md),
[ADR-0021](../docs/adr/0021-benchmark-design-and-limits.md) and the
[sequence diagram](../docs/architecture/sequence-benchmark-run.md).

## Score the systems (`make bench`)

```bash
make up
export INCIDENTPILOT_LLM_TEMPERATURE=0
export INCIDENTPILOT_INCIDENT_MEMORY_ENABLED=false
make api                                       # in another terminal, with GROQ_API_KEY set
make bench                                     # 79 scenarios x 3 systems x 3 repeats
make bench ARGS="--limit 15 --repeats 1"       # a quick subset
make bench ARGS="--only payments-error-rate --systems single-agent"
```

For each scenario the runner injects the fault once, waits for the alert, then asks each
system to diagnose it three times while the fault is still active, and cleans up. Results:

- `results/<date>.jsonl`: every diagnosis as it finishes. Run the same command again to resume;
  finished scenarios are not injected again.
- `results/<date>.json`: settings, every score and the summary per system.
- `results/<date>.md`: the table below, filled in.

| Metric | multi-agent | single-agent |
| --- | --- | --- |
| Top-1 and top-3 service accuracy (%) | mean ± sd | mean ± sd |
| Top-1 root-cause accuracy (%) | | |
| Top-3 root-cause accuracy (%) | | |
| No root cause named (%) | | |
| Citation validity (%) | | |
| Median and p95 time to diagnosis (s) | | |
| Tokens and cost per incident | | |

A diagnosis is right when the candidate's service (or one the ground truth accepts) and its
category both match. "No root cause named" is the share of finished diagnoses that named no
cause, such as an "insufficient evidence" report; it is counted apart from failures. Every
scenario here has a known cause, so each one is also wrong: the catalog does not yet test
whether a system abstains when the evidence really is missing. Citation validity counts distinct IDs visible to the model over distinct
IDs cited in each answer, pooled within the run. This metric uses the legacy JSON
key `evidence_precision`. It measures ID validity, not whether an observation
proves a claim. Use a fresh journal name after changing the model, prompts, labels
or scoring definition. The fixed alert-only control reads only the selected alert.
The cross-service table separately scores the 25 scenarios where the alerting service is
never accepted as the cause: 15 cascades and the 10 harder ones below. For fault types the
prompts were never tuned on, run the held-out subset (see "Held out"). `--parallel N` runs N diagnoses at
once during a scenario; scenarios always run one by one. The results folder is git-ignored;
commit a run you want to keep with `git add -f`.

## Offline, without the stack or a model (`make bench-offline`)

```bash
make bench-offline                      # 79 scenarios x 3 repeats, a few seconds
make bench-offline ARGS="--repeats 1 --seed 3 --name quick"
```

`offline.py` simulates the evidence a run would collect for each scenario (the metric series the
metrics agent asks for, the error lines the logs agent finds, the commits the code agent lists),
following the demo's behaviour, with +-15% jitter and a 10% chance that a series or a service's
logs are missing. It then scores four systems: the alert-only rule, the telemetry engine on its
own (ADR-0043), and the critic's report built from the same synthetic investigator claims with
the telemetry check off and on. The synthetic claims follow a stated noise model
(`SyntheticInvestigator`), so read those two columns as "how much the check corrects a noisy
investigator". It also reports the Brier score and the expected calibration error of the named
cause's confidence. Results go to `results/<name>.md` and `results/<name>.jsonl`. This tests the
deterministic logic; only `make bench` tests the product on the real demo.

## What each part adds: the component ladder

To see whether the critic, the tools and retrieval are worth their time and tokens, score
systems that differ in one part at a time:

| System | What it is |
| --- | --- |
| `alert-only` | A fixed rule: the alerting service with its alert's usual categories. No model. |
| `llm-only` | One model call that sees only the alert; no tools, so nothing is cited. |
| `single-agent` | One model with every tool, no plan and no critic. |
| `core` | The full pipeline (planner, investigators, critic) in the bench process. |
| `core-no-critic` | `core` without the critic's review step. |
| `core-keyword-search` | `core` with keyword-only runbook search instead of hybrid retrieval. |
| `core-memory` | `core` with incident memory, kept for the whole bench run. |
| `core-v2` | `core` with every v2 optimization on (ADR-0031); `make bench-compare` scores it against `core`. |

The `core-*` systems run the product's own code with its settings at temperature 0 and differ
from `core` in exactly one thing, so compare each with `core` (not with `multi-agent`, which
goes through the API process). Incident memory is off in every system except `core-memory`,
whatever the environment says, so no other rung can learn from earlier scenarios. Every
system has the same run budget.

```bash
make bench ARGS="--subset nightly --repeats 1 --name ladder --systems alert-only,llm-only,single-agent,core,core-no-critic,core-keyword-search,core-memory"
```

`core-memory` only differs from `core` once memory has something in it, so it helps most
over many scenarios or several repeats. Each `core-*` diagnosis costs about as much as a
`multi-agent` one, so on Groq's free tier run the ladder in parts with `--limit` and resume
(see `docs/langgraph-comparison.md`).

## Nightly smoke run and the baseline

The nightly workflow (`.github/workflows/nightly-evals.yml`, ADR-0022) runs the 15 scenarios in
`subsets/nightly.txt` once per system and compares the result with `baseline.json`:

```bash
make bench ARGS="--subset nightly --repeats 1 --name nightly"
uv run python -m benchmark.compare benchmark/results/nightly.json --require-nightly
```

The nightly gate requires successful diagnoses from both model systems on all 15
selected scenarios, including four cascades and two harder ones. Multi-agent service accuracy must meet
NFR-2 (70% top-1 and 85% top-3). These are requirements, not observed baselines.
Custom subsets bypass the nightly comparison.

A metric fails when it is more than `tolerance_points` (5) below the baseline, or missing from
the results. The committed baseline starts with `null` metrics, which never fail. After the first
nightly run you are happy with, download its `nightly-bench` artifact and write it in:

```bash
uv run python -m benchmark.compare path/to/nightly.json --require-nightly --write-baseline
git add benchmark/baseline.json
```

Before a release, run the full 79 scenarios with three repeats (`make bench`) and keep the
results with `git add -f benchmark/results/<date>.*`.

## The 79 scenarios (`scenarios.yaml`)

`make bench-generate` rewrites `scenarios.yaml` from `faults.yaml` and the templates in
`generate.py`: seven fault families (error rate, latency, slow query, memory leak, dependency
timeout, bad config, service down) across services and intensities, each with a seeded warm-up
of 20, 45 or 90 s. About a third also run a mild *noise* fault (80 ms latency or 1% errors) on an
unrelated service, under every alert threshold, so the labelled root cause stays the only one.
Ids say what each one is, for example `latency-payments-1500ms-w45-noisy`. Edit the templates,
never the YAML; `make check` fails if the file and the generator disagree.

### Harder scenarios (IP-31)

In the first 54 scenarios the alerting service is always an acceptable answer, so a fixed rule
that names it with its alert's usual categories (`alert-only`) gets 98% top-3 accuracy without
reading any evidence. Fifteen cascades and ten harder scenarios fire the alert upstream of the
fault, and each harder kind adds something that points the wrong way:

| Kind | What happens |
| --- | --- |
| `two-faults` | Two real faults at once; only one explains the alert that fired. |
| `misleading-deploy` | A harmless change to the alerting service just before the fault elsewhere. |
| `missing-telemetry` | The faulty service writes no logs (`quiet_logs`); its metrics still show it. |
| `noisy-neighbour` | A healthy service logs misleading errors (`log_noise`) that blame another one. |
| `no-cause` | The faulty service writes no logs and serves no metrics: only its callers show it failed, not why. The ground truth says `expect_no_cause`, so naming no cause is right and naming any is wrong. |

The alert-only control on the current catalog (in-sample, from the labels alone):

| Scenarios | Top-1 service | Top-1 root cause | Top-3 root cause |
| --- | --- | --- | --- |
| First 54 (alert on the faulty service) | 100% | 64.8% | 98.1% |
| 15 cascades | 0% | 0% | 0% |
| 10 harder scenarios | 0% | 0% | 0% |
| All 79 | 68.4% | 44.3% | 67.1% |
| Held out (15) | 60.0% | 60.0% | 60.0% |

A system has to read the evidence to score on the last 25. One limit: the bench applies a
code change to the working tree and rebuilds the service but does not commit it, while the
code agent reads only committed history (`git log`, `git show`). So the deploy in
`misleading-deploy`, like the bad commits in the hand-written scenarios, is not yet visible to
the agents as a commit.

### Held out

`subsets/held-out.txt` lists every scenario whose root cause is a latency fault (15, including
latency cascades). It is written by `make bench-generate`, and a test keeps all of them out of
`subsets/nightly.txt`, the subset used to judge prompt and ranking changes. Run it to see how a
change does on a fault type it was not tuned on:

```bash
make bench ARGS="--subset held-out --repeats 1 --name held-out"
```

## Run it

```bash
make up                                        # demo + observability stack
make bench-list                                # the 10 scenario ids
make bench-one SCENARIO=payments-error-rate    # one scenario, about 2 to 4 minutes
make bench-all                                 # all 10 in a row, about 45 minutes
```

Each run writes `benchmark/results/<time>-<id>.json` with the status, seconds to alert, the
matching alert, the full Alertmanager webhook payload, the injection steps and the ground truth.
The command exits non-zero if the expected alert didn't arrive within `--timeout` (240 s).

## Scenarios

| id | injection | expected alert | root cause | category |
| --- | --- | --- | --- | --- |
| payments-bad-commit-fee-fraction | bad commit in payments | HighErrorRate payments | payments | code_change |
| inventory-bad-commit-n-plus-one | bad commit in inventory | HighLatency inventory | inventory | code_change |
| payments-error-rate | 30% errors | HighErrorRate payments | payments | application |
| inventory-latency | +900 ms | HighLatency inventory | inventory | application |
| orders-memory-leak | 0.2 MB per request | MemoryGrowth orders | orders | resource |
| payments-bad-config-fee | fee_percent = -5 | HighErrorRate payments | payments | config |
| orders-inventory-timeout | orders to inventory times out | HighErrorRate orders | orders (or inventory) | network |
| inventory-slow-query | stock query +1.5 s | HighLatency inventory | inventory | database |
| payments-down | container stopped | ServiceDown payments | payments | availability |
| orders-bad-config-price | unit_price = "9,99" | HighErrorRate orders | orders | config |

## Adding a scenario

1. Add an entry to `faults.yaml`. For a bad commit, put a patch in `patches/` made with
   `git diff` against the current demo code.
2. `make check` validates the catalog, checks the expected alert exists and that patches apply.
3. Run it with `make bench-one SCENARIO=<id>`. The Benchmark workflow runs it in CI too.

A bad commit is applied to your working tree and rebuilt into the container for the length of
the run, then reverted. Don't run one while you have unsaved edits to the same service.


## Retrieval by corpus

Run both evaluations before changing production search defaults. JSON scores include
median query latency in milliseconds. These commands use the in-memory backend.

```bash
uv run python -m benchmark.retrieval_eval --kind runbook --out reports/runbooks.json
uv run python -m benchmark.retrieval_eval --kind incident --out reports/incidents.json
```
