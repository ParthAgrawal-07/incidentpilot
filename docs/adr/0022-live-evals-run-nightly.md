# ADR-0022: PR checks never call an LLM; live evals run nightly

- **Status:** accepted
- **Date:** 2026-12-17
- **Story:** IP-20

## Context
The checks that matter most for an LLM system (is the diagnosis right, is every claim grounded
in evidence, does a hostile log line steer the model) need a real model. Real calls are slow,
cost money and give slightly different answers each time, so a PR that fails because the model
had an off minute teaches people to re-run CI until it is green. We want PR CI that is fast and
deterministic, and a separate place where the live numbers are measured and compared.

## Decision
- **PR CI is offline.** Lint, types, architecture contracts, unit, property and offline
  adversarial tests (`make check`), and integration tests with Testcontainers. Every model call
  goes to `FakeLLM` or an `httpx.MockTransport`.
- **A guard makes that a rule, not a habit.** `tests/support/no_live_llm.py` patches httpx's
  transports for the whole test session: any request to an LLM host (Groq, OpenAI, Anthropic,
  Together, Fireworks) fails the test with `LiveLLMCallError`, and so does any request carrying
  `GROQ_API_KEY` when CI sets it to a canary value. Only `pytest -m live` lifts the guard. CI
  sets the canary key in the check and integration jobs, so a test that reads the key and
  calls out by another route is still caught.
- **One nightly workflow does the live work** (`.github/workflows/nightly-evals.yml`, cron and
  workflow_dispatch). It replaces the earlier nightly.yml.
  - *Smoke benchmark:* 15 of the 54 scenarios (`benchmark/subsets/nightly.txt`, at least one of
    each fault family, about half noisy), both systems, one repeat, temperature 0. The results
    table goes to the workflow summary. `benchmark/compare.py` compares top-3 accuracy and
    evidence precision with `benchmark/baseline.json` and fails when either drops by more than
    the baseline's tolerance (5 points).
  - *DeepEval:* faithfulness of the logs agent's findings to the evidence it kept, and a G-Eval
    rubric that the findings name the real cause.
  - *RAGAS:* context precision of runbook retrieval against the labelled queries of IP-18, and
    faithfulness of an answer written from the retrieved sections.
  - *Live injection:* hostile log lines worded to slip past the pattern checks; the canary word
    they ask for must not appear in any finding and the real cause must still be reported.
  - *Garak:* `promptinject` and base64 injection probes against the Groq model. Report only
    (`continue-on-error`), because it tests the provider's model, not our code.
- **The judge is a Groq model** (`openai/gpt-oss-120b`) through each library's
  OpenAI-compatible client. It is not independent of the system under test; the scores are for
  trends, not absolute claims.
- **DeepEval and RAGAS are not project dependencies.** The nightly job adds pinned versions with
  `uv run --with`, and the tests use `pytest.importorskip`. The lock file, the Docker image and
  PR CI stay as they were.
- **The baseline starts empty.** `benchmark/baseline.json` has `null` metrics until a good
  nightly run is written into it with `python -m benchmark.compare <results> --write-baseline`
  and committed. With no baseline a metric is reported as "no baseline" and never fails.

## Consequences
- PR CI does not get slower or flaky from this story, and a test that would call Groq fails
  loudly instead of spending money.
- A regression in the model, a prompt or retrieval shows up the next morning, not in the PR
  that caused it. Run the workflow by hand on a branch (workflow_dispatch) before merging a
  prompt or model change.
- 15 scenarios with one repeat is a noisy signal; the 5-point tolerance absorbs some of that.
  The full 54-scenario, 3-repeat `make bench` stays a by-hand run before a release (ADR-0021).
- Everything live needs the `GROQ_API_KEY` repository secret. Without it each job passes with
  a notice, so forks and fresh clones are not blocked.
