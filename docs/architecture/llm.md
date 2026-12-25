# LLM calls (IP-9)

Agents ask for a model reply through the `LLMClient` port. They say what the call is for
(`LLMTask`), give the messages and a Pydantic schema, and get back a validated object plus a
record of every attempt, its tokens and its cost. Which model answers, how often it is retried
and when it falls back is decided by the adapter. See
[ADR-0011](../adr/0011-llm-port-and-groq-adapter.md) for the reasoning.

## Classes

```mermaid
classDiagram
    direction LR

    class LLMClient {
        <<Protocol>>
        +complete(request: LLMRequest~T~) LLMResponse~T~
    }
    class LLMRequest~T~ {
        +LLMTask task
        +tuple~Message~ messages
        +type~T~ schema
        +int max_tokens
        +float temperature
    }
    class LLMResponse~T~ {
        +T value
        +str model
        +tuple~Attempt~ attempts
        +usage() TokenUsage
        +cost_usd() Decimal
        +fell_back() bool
    }
    class Attempt {
        +str model
        +outcome: ok | rate_limited | unavailable | bad_output | rejected
        +TokenUsage usage
        +Decimal cost_usd
    }
    class TokenUsage {
        +int prompt_tokens
        +int cached_prompt_tokens
        +int completion_tokens
        +int total_tokens
    }
    class ModelPrice {
        +Decimal input_per_mtok
        +Decimal output_per_mtok
        +Decimal cached_input_per_mtok
        +cost(usage) Decimal
    }
    class LLMError {
        +tuple~Attempt~ attempts
    }
    class GroqLLMClient {
        -httpx.AsyncClient http
        -SecretStr api_key
        -GroqCatalog catalog
        -ModelRateLimiter limiter
        -RetryPolicy retry
        +complete(request) LLMResponse
    }
    class GroqCatalog {
        +dict models
        +dict routes
        +route(task) tuple~str~
        +limits() dict
        +with_overrides(rpm, tpm) GroqCatalog
    }
    class ModelSpec {
        +str name
        +ModelPrice price
        +RateLimits limits
        +int max_completion_tokens
        +output: json_schema | json_object
    }
    class ModelRateLimiter {
        +acquire(model, tokens)
        +penalise(model)
    }
    class TokenBucket {
        +acquire(amount)
        +drain()
    }
    class CircuitBreaker {
        +allow() bool
        +succeeded()
        +failed()
    }
    class BudgetedLLMClient {
        -LLMClient inner
        -BudgetTracker budget
        +complete(request) LLMResponse
    }
    class FakeLLM {
        +reply(task, value)
        +list requests
        +complete(request) LLMResponse
    }

    LLMClient <|.. GroqLLMClient
    LLMClient <|.. FakeLLM
    LLMClient <|.. BudgetedLLMClient
    BudgetedLLMClient o-- LLMClient : wraps
    LLMClient ..> LLMRequest
    LLMClient ..> LLMResponse
    LLMResponse *-- Attempt
    Attempt *-- TokenUsage
    LLMError <|-- LLMUnavailableError
    LLMError <|-- LLMRequestError
    LLMError *-- Attempt
    GroqLLMClient --> GroqCatalog
    GroqLLMClient --> ModelRateLimiter
    GroqLLMClient *-- CircuitBreaker : one per model
    GroqCatalog *-- ModelSpec
    ModelSpec *-- ModelPrice
    ModelRateLimiter *-- TokenBucket : two per model
```

Layers: the request, response, usage and price types and the port live in the domain.
`BudgetedLLMClient` is in the orchestrator because it charges the run's `BudgetTracker`.
`GroqLLMClient`, the catalog and the rate limiter are adapters, and `FakeLLM` is the in-memory
adapter used by unit tests. `bootstrap.llm_client(settings)` yields a `GroqLLMClient` with its
HTTP client and limiter; agents wrap it per step as `BudgetedLLMClient(llm, ctx.budget)`, since
the budget belongs to the run.

## Default routes

| Task | First model | Fallback | Reasoning effort |
| --- | --- | --- | --- |
| `plan` | `openai/gpt-oss-120b` | `openai/gpt-oss-20b` | medium |
| `critique` | `openai/gpt-oss-120b` | `openai/gpt-oss-20b` | medium |
| `fix` | `openai/gpt-oss-120b` | `openai/gpt-oss-20b` | medium |
| `summarize` | `openai/gpt-oss-20b` | `openai/gpt-oss-120b` | low |

Prices are the ones on Groq's model pages on 2026-12-14, per million tokens: 120b is $0.33
input ($0.17 when the prompt is cached) and $0.71 output; 20b is $0.17 input and $0.36 output.
Cost is worked out exactly with `Decimal`, so a run's total adds up to the cent. Limits default to Groq's base plan (10 requests and 8,000 tokens a minute per model);
`INCIDENTPILOT_LLM_REQUESTS_PER_MINUTE` and `INCIDENTPILOT_LLM_TOKENS_PER_MINUTE` raise them
for a paid plan.

## One call, with a retry and a fallback

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant B as BudgetedLLMClient
    participant G as GroqLLMClient
    participant L as ModelRateLimiter
    participant API as Groq API

    A->>B: complete(plan request, max_tokens 2048)
    B->>B: remaining tokens? lower max_tokens to fit
    B->>G: complete(request)
    G->>L: acquire(gpt-oss-120b, prompt + max tokens)
    G->>API: POST /chat/completions (json_schema)
    API-->>G: 429, retry-after 2
    G->>L: penalise(gpt-oss-120b)
    G->>G: sleep 2 s (retry-after, capped at 30 s)
    G->>API: POST /chat/completions
    API-->>G: 503
    G->>G: sleep with jittered backoff
    G->>API: POST /chat/completions
    API-->>G: 503 (3rd attempt, give up on this model)
    G->>L: acquire(gpt-oss-20b, ...)
    G->>API: POST /chat/completions
    API-->>G: 200, JSON content, usage
    G->>G: validate JSON against the schema
    G-->>B: LLMResponse(value, model 20b, 4 attempts)
    B->>B: charge tokens and cost of the reply
    B-->>A: LLMResponse (fell_back = true)
```

If every model on the route fails, the client raises `LLMUnavailableError` with all attempts;
`BudgetedLLMClient` charges whatever tokens those attempts used and re-raises, so a failing
call still counts against the run's budget.

A model that gives no answer five times in a row (timeout, dropped connection or 5xx) is skipped
for 30 s, then tried once ([ADR-0052](../adr/0052-time-limits-and-circuit-breakers.md)).

## How each reply is handled

```mermaid
stateDiagram-v2
    [*] --> Send
    Send --> Ok: 200 and content matches the schema
    Send --> BadOutput: 200 but cut off (finish_reason length) or invalid JSON or fails the schema
    Send --> BadOutput: 400 json_validate_failed or tool_use_failed
    Send --> RateLimited: 429
    Send --> Unavailable: 5xx, timeout, connection error
    Send --> Unavailable: 404 model_not_found or model_decommissioned
    Send --> Rejected: any other 4xx (bad key, bad request)

    Ok --> [*]: return the value
    RateLimited --> Wait: drain the model's buckets
    Unavailable --> Wait: retry the same model
    Wait --> Send: attempts left and wait at most 30 s
    Wait --> NextModel: no attempts left or wait too long
    BadOutput --> NextModel: another model may follow the schema
    Unavailable --> NextModel: model gone (404 codes)
    NextModel --> Send: models left on the route
    NextModel --> Failed: route exhausted
    Rejected --> [*]: raise LLMRequestError
    Failed --> [*]: raise LLMUnavailableError
```

A bad reply is not retried on the same model, because the same prompt usually gives the same
kind of mistake; the fallback model gets a fresh try. A rejected request is not retried at all,
since a bad key or a malformed request fails the same way everywhere.
