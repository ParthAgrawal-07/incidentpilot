# Fan-out and early exit under Groq's rate limits (IP-25)

How many steps a run should run at once, and what the early critic saves, measured with the
offline pipeline and a simulated Groq. Live numbers come from `make bench-compare`.

## Method

`tools/profile_run.py --simulate-groq` runs the real planner, five investigators (logs,
metrics and code of payments; logs and metrics of orders), the critics and the
`DagScheduler`. Only the model is simulated: each call takes 2 s (gpt-oss-20b summaries) or
5 s (gpt-oss-120b plan and critique), and every model has the base plan's 10 requests and
8,000 tokens a minute, enforced by the product's own `TokenBucket`s. Prompt tokens are
characters / 4. Time runs 60 times faster and is reported in simulated seconds; each cell is
the median of 3 runs, measured on 2026-12-19.

```bash
for c in 1 2 4 6; do
  uv run python -m tools.profile_run --runs 3 --simulate-groq --concurrency $c --optimizations ""
  uv run python -m tools.profile_run --runs 3 --simulate-groq --concurrency $c \
    --optimizations parallel_early_exit
done
# --limits-scale 10 for a 10x higher tier; INCIDENTPILOT_EARLY_EXIT_CONFIDENCE=0.95 forces no exit
```

## Results

Seconds per run (model calls, estimated prompt tokens). "v2, exit" is the early critic
confirming the cause; "v2, no exit" is it declining, so every step still runs.

| Steps at once | v1 | v2, exit | v2, no exit |
| ---: | ---: | ---: | ---: |
| Base plan (10 RPM, 8k TPM) | | | |
| 1 | 51.8 | 17.5 | |
| 2 | 52.1 | 15.3 | |
| 4 | 52.4 (7, 14,733) | 13.2 (5, 8,723) | 52.6 (8, 16,062) |
| 6 | 53.1 | 13.5 | 52.6 |
| 10x limits (100 RPM, 80k TPM) | | | |
| 1 | 22.5 | 17.5 | |
| 2 | 18.1 | 15.8 | |
| 4 | 16.1 | 13.4 | 21.2 |
| 6 | 13.5 | 13.2 | 21.8 |

## What it shows

- **On the base plan, more parallelism buys nothing.** A run needs about 15,000 prompt tokens
  and the summary model allows 8,000 a minute, so v1 takes about 52 s whether 1 or 6 steps
  run at once: the token bucket, not the scheduler, sets the pace.
- **Not making calls is what helps.** When the early critic confirms the cause, the orders steps
  and the final critic never call the model: 2 fewer calls, 41% fewer prompt tokens and 75%
  less time (52.4 s to 13.2 s).
- **When it does not confirm, v2 costs a little.** The early critic is one more call (+9%
  tokens). On the base plan the time is unchanged; on a 10x tier, where v1 is no longer
  token-bound, the gated steps start about 5 s later (16.1 s to 21.2 s at 4 at once).
- **Chosen: 6 steps at once in v2** (`INCIDENTPILOT_FANOUT_CONCURRENCY`). It ties with 4 on the
  base plan (within 0.3 s) and is the fastest v1 setting on a higher tier, where it lets the
  gated wave run in one go. v1 keeps `INCIDENTPILOT_WORKER_CONCURRENCY` (4).

The simulation trusts the scripted model to confirm the payments cause, as it does here. On
real incidents the early critic declines more often (cascades whose cause is another service),
which is what `make bench-compare` and the threshold (0.85) are for.
