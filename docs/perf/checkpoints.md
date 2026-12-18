# Bytes written per run checkpoint (IP-36)

Measured with `uv run python -m tools.measure_checkpoints` (needs Docker), on 2026-12-18. The
script runs the real `DagScheduler` and `PostgresStateStore` against a throwaway Postgres 16 on
a chain of steps. Each step returns 60 evidence items with 250-character summaries and two
findings, the shape the repository review measured. Bytes are the size of the parameters of
every INSERT, UPDATE and DELETE the store sends, so they compare layouts, not Postgres's own
storage. "Final run" is the finished run as JSON.

## Before: one JSONB document per run, finished outputs referenced while running (PR #66)

| Steps | Statements | Bytes written | Final run | Written / final |
| ---: | ---: | ---: | ---: | ---: |
| 2 | 11 | 165 KB | 49 KB | 3.4x |
| 4 | 17 | 340 KB | 98 KB | 3.5x |
| 8 | 29 | 722 KB | 195 KB | 3.7x |
| 16 | 53 | 1,627 KB | 390 KB | 4.2x |

## After: a header, a row per step, and rows for findings and evidence, written when changed

| Steps | Statements | Bytes written | Final run | Written / final |
| ---: | ---: | ---: | ---: | ---: |
| 2 | 33 | 115 KB | 49 KB | 2.4x |
| 4 | 61 | 228 KB | 98 KB | 2.3x |
| 8 | 117 | 454 KB | 195 KB | 2.3x |
| 16 | 229 | 906 KB | 390 KB | 2.3x |

The ratio no longer grows with the length of the run: every checkpoint writes only what
changed. At 16 steps the run writes 44% fewer bytes. There are more, smaller statements: a
step that changes gets its row upserted and its findings and evidence replaced.

What is left is about 2x on purpose. Each step's output and evidence are written once to its
rows and once to `step_results`, which a resumed worker reuses when it crashed after the step
finished but before the run was saved (ADR-0010). The run header and a step's row are also
written again on each status change, which is small next to the evidence.
