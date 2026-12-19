# ADR-0037: Visitors can run the live demo on their own Groq key

- **Status:** proposed
- **Date:** 2026-12-19
- **Story:** none (launch)

## Context
A demo run takes about 30,000 tokens, so Groq's free tier has room for about 5 demos a day
(ADR-0036). Visitors who want more can bring their own key. That key is a credential that can cost
its owner money. The API plans the run and a separate worker process executes it, so the key has to
travel between them, and the only channels are Postgres and Redis, which both write to disk.

## Decision
`POST /v1/demo/runs` takes an optional `groq_api_key`. The server asks Groq whether it is valid
(`GET /models`, no tokens), plans with it, and stores it through the `RunKeyStore` port for the
worker. `OwnKeyHandlers` gives each step handlers built with its run's key.

- **Encrypted:** `RedisRunKeyStore` encrypts with Fernet, under a key derived from the webhook
  secret that the API and the worker already share. Redis snapshots hold only ciphertext.
- **Short-lived:** deleted when the demo ends, and after an hour at the latest. The worker keeps the
  client built with it in memory until it handles another run's step.
- **Not repeated:** it is a `SecretStr`, never in the run, its report, events, logs or errors.
- **No fallback:** a marker records that a run had its own key. If the key is gone the step fails;
  it never spends the server's quota.

Demos on an own key skip the daily limit but still run one at a time, at most 10 a day per visitor.
A refused key uses up one of those, so the route is no use for testing stolen keys.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Call Groq from the browser | the key never reaches us | the agents, tools and evidence are on the server | would mean a second implementation |
| Store the key in the clear with an expiry | simpler | it reaches disk in Redis snapshots | a credential should not |
| Keep it in the API's memory | nothing stored | the worker is another process | cannot reach it |
| Accounts with saved keys | enter it once | long-lived credentials to protect | far more risk than a demo needs |

## Consequences
- Visitors have to trust this server for one run. The page says what happens to the key and
  suggests making one just for this.
- The key passes through Vercel's and Caddy's TLS proxies. Neither is set up to log bodies.
- Someone who controls the VM during a run could read the key.
- `cryptography`, already installed through another package, is now a direct dependency.
- Changing the webhook secret makes the keys of runs in progress unreadable; those runs fail.
