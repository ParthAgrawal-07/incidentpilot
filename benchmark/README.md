# Benchmark: fault catalog with ground truth

`faults.yaml` lists 10 ways to break the demo, the alert each one must fire, and the true root
cause. IncidentPilot's diagnoses are scored against it (FR-8). Design notes:
[ADR-0006](../docs/adr/0006-benchmark-fault-catalog.md) and the
[sequence diagram](../docs/architecture/sequence-benchmark-run.md).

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
