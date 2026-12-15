# ADR-0011: One LLM port, a Groq adapter with routing, retries, fallback and rate limits

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-9

## Context
Every agent (planner, critic, fixer, summariser) needs model calls that return structured
data, stay inside the run's token and cost budget (ADR-0008) and survive the free tier's tight
limits and occasional outages. Agents must not know which provider or model answers, and unit
tests must never call the network (ADR-0007). Groq is the provider chosen in ADR-0002 for its
speed and low prices.

Two facts checked on 2026-12-14 changed the plan in issue #9:
- **The Llama models named in the issue are gone.** Groq's deprecations page lists
  `llama-3.3-70b-versatile` and `llama-3.1-8b-instant` as shut down for on-demand use on
  2026-08-16 (enterprise contracts only). Calls to them now fail with `model_decommissioned`.
- **Structured output:** Groq supports `response_format: json_schema` for
  `openai/gpt-oss-120b` and `openai/gpt-oss-20b`, in a strict mode and a best-effort mode.
  Best-effort replies that do not match the schema fail with HTTP 400 `json_validate_failed`.

## Decision
- **Port in the domain.** `LLMClient.complete(LLMRequest[T]) -> LLMResponse[T]` is generic
  over a Pydantic model `T`. A request names its `LLMTask` (`plan`, `critique`, `fix`,
  `summarize`), not a model. The response carries the validated value, the model that answered
  and every `Attempt` with its outcome, tokens and exact `Decimal` cost. Failures raise
  `LLMUnavailableError` (nothing usable from any model) or `LLMRequestError` (the request
  itself was refused), both carrying the attempts so their tokens can still be charged.
- **Routing by task in a catalog.** `GroqCatalog` maps each task to a route of models, primary
  first. Defaults: `plan`, `critique` and `fix` go to `gpt-oss-120b` with `gpt-oss-20b` as the
  fallback; `summarize` goes the other way round (cheaper model first). The two GPT-OSS models
  back each other up in place of the retired Llama pair. Effort is `medium` for reasoning tasks
  and `low` for summaries.
- **Structured output: best-effort `json_schema`, then validate ourselves.** The client sends
  the Pydantic JSON schema with `strict: false` (strict mode rejects common schema features
  such as defaults and `format`), then validates the reply with Pydantic. A reply cut off by
  `max_tokens`, invalid JSON, a schema failure, or a 400 `json_validate_failed` is a
  `bad_output` attempt. Its tokens are still recorded.
- **Retries and fallback.**
  - 429: the model's rate-limit buckets are drained and the call waits for `retry-after`.
  - 5xx, timeouts and connection errors: retry the same model with jittered exponential
    backoff (`RetryPolicy`, 1 s base, ×2, 20 s cap), up to 3 attempts per model.
  - A wait longer than 30 s, a bad output, or a retired model (`model_decommissioned`,
    `model_not_found`) moves on to the next model on the route.
  - Any other 4xx (bad key, malformed request) is not retried: `LLMRequestError`.
- **Client-side rate limiting.** `ModelRateLimiter` keeps two token buckets per model, one for
  requests and one for tokens (prompt estimate plus `max_tokens`), sized from Groq's base plan
  (10 requests and 8,000 tokens per minute). Settings raise them for a paid plan. Waiting
  before the call is cheaper than a 429 and keeps several workers from hammering the API.
- **Cost from a price table.** `ModelPrice` holds the per-million-token prices from Groq's
  model pages on 2026-12-14 (120b: $0.33 input, $0.17 cached input, $0.71 output; 20b: $0.17
  input, $0.36 output). Prices change, so they live in one place in the catalog.
- **Budget enforcement in the orchestrator.** `BudgetedLLMClient` wraps any `LLMClient`. It
  refuses a call when the run has no tokens left, lowers `max_tokens` to what remains, and
  charges tokens and cost for every call, failed ones included.
- **Key handling.** `GROQ_API_KEY` is read only from the environment or the git-ignored `.env`
  as a `SecretStr`; it is never logged, and `repr` of the client leaves it out.
  `bootstrap.llm_client()` fails with a clear message when it is missing.
- **Testing.** `FakeLLM` (scripted replies per task) for agents and the orchestrator; an
  httpx `MockTransport` fake of the Groq API for the adapter; one contract suite both pass;
  black-box decision tables; and live tests in `tests/live` that run nightly only when the
  `GROQ_API_KEY` repository secret exists and are skipped otherwise.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Keep the Llama models from the issue | Matches the issue text | Shut down for on-demand use since 2026-08-16 | Calls would fail |
| Groq's own Python SDK | Typed client, built-in retries | Its retries cannot fall back to another model or feed our rate limiter and budget; another dependency to mock | `httpx` is already a dependency and fully mockable |
| LiteLLM or another multi-provider router | Many providers, fallbacks built in | Large dependency, hides the retry and cost rules this project should show and test | Our router is about 250 lines with full tests |
| Strict `json_schema` mode | The API guarantees the shape | Rejects schemas with defaults, `format` and some unions that our models use | Best-effort plus Pydantic validation, with fallback on failure |
| Tool calling for structured output | Widely supported | More moving parts than `response_format`; same validation still needed | Not needed |
| Rely on 429s instead of client-side buckets | Simpler | Wastes attempts and time; several workers make it worse | Buckets are cheap and tested with Hypothesis |

## Consequences
- The prompt tokens used for rate limiting are an estimate (characters / 4), so the buckets
  are a little conservative; a 429 still drains them if the estimate is low.
- Failed attempts cost money and are charged, so a flaky provider shows up in the budget.
- Prices and limits are code; when Groq changes them, `catalog.py` and this ADR change too.
- The live tests need a key and network access to `api.groq.com`; they never run on pull
  requests, so the adapter's correctness on PRs rests on the fake API and the contract tests.
- The `LLMClient` port does not stream. Streaming can be added as a second method when a UI
  needs it.
