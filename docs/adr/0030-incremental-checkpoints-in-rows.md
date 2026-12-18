# ADR-0030: Store runs as rows and write only the rows that changed

- **Status:** accepted
- **Date:** 2026-12-18
- **Story:** IP-36

## Context
Each checkpoint saved the whole run as one JSONB document (ADR-0010). The repository review
measured about nine times the final run size serialised over an eight-step run. PR #66 cut
that by leaving finished step outputs out of the document while a run is running and pointing
at `step_results` instead (`result_refs`), but every save still rewrote the graph (each step's
inputs, with the alert in every one), every step state and the header, and the final save
wrote the whole run again. Measured: 3.4x the final size at 2 steps, 4.2x at 16, growing with
the length of the run.

## Decision
Store a run as rows: the header in `runs.document`, one `run_steps` row per step (position,
definition, state without its findings and evidence), and one row per finding and evidence
item in `run_findings` and `run_evidence`. `run_rows.to_rows` and `from_rows` convert between
a `Run` and its rows; both are pure, and a Hypothesis test checks they round-trip.

The store keeps, per run, a digest of each row as it last wrote or read it (at most 1,024
runs, oldest dropped). A save writes the header if its digest changed and, for each step whose
digest changed, upserts its row and replaces its findings and evidence; nothing else. Loading
a run refreshes the digests, so a worker that resumes a run does not rewrite what it read.
Migration 0004 splits existing runs in plain JSON (filling in `result_refs` first) and its
downgrade puts them back together. The `result_refs` mechanism is removed.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Keep one document, send JSON patches | One table | Postgres has no cheap partial JSONB update for nested arrays; still rewrites the row | Rows make "what changed" explicit |
| Compare with the database instead of a digest cache (`WHERE ... IS DISTINCT FROM`) | No in-process state | Every save still sends every row over the wire | The bytes sent are what grows |
| Also drop `step_results` and serve cached results from the rows | Writes each output once | A crash after a step finishes but before the run is saved would lose the result | It is the idempotency record (ADR-0010) |

## Consequences
- Bytes written per run are now about 2.3x the final run at every length, down from 3.4x to
  4.2x; 44% fewer at 16 steps (`docs/perf/checkpoints.md`). The remaining 2x is the
  deliberate copy in `step_results`.
- The digest cache is per store instance. It is safe because only the claim holder writes a
  running run (owner fencing, PR #66) and every path that changes a run loads it first; a
  store that has not seen a run writes all of it.
- More, smaller statements per checkpoint. Loading a run reads four tables instead of one row.
- `runs_with_status` loads each run by id (used for indexing, not by workers).
