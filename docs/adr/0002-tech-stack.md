# ADR-0002: Technology stack

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-2

## Context
The product goal is a cited diagnosis in under 60 s median (NFR-1) at a low cost per incident
(NFR-3), running on a 16 GB laptop (NFR-6), with every LLM call traced (NFR-5). The project is
built by one developer in six weeks, so each choice must also be cheap to run and easy to explain.

## Decision
| Concern | Choice |
| --- | --- |
| LLM inference | Groq (OpenAI-compatible API) behind an `LLMPort` |
| Orchestration | Our own async orchestrator (planner, parallel agents, critic), with a LangGraph version built later for comparison |
| API | FastAPI with Pydantic models |
| State and history | PostgreSQL (incidents, evidence, reports; pgvector for retrieval) |
| Queue and cache | Redis (job queue, short-lived cache, rate limiting) |
| Tools | Model Context Protocol (MCP) servers for Prometheus, Loki, Git and config |
| Telemetry | OpenTelemetry for traces and metrics of our own system |

### Why each one
- **Groq over OpenAI or Anthropic as the default:** very low latency per token on open-weight
  models, which matters most for a 60 s budget with several agent calls, and a free tier that
  fits a student project. The `LLMPort` keeps OpenAI or Anthropic one adapter away, and the eval
  suite can compare them.
- **Own orchestrator, compared with LangGraph, over framework-only:** writing the planner,
  fan-out, timeouts and critic loop ourselves keeps the control flow explicit and testable with
  a FakeLLM. Building the same graph in LangGraph later (IP-23) gives a measured comparison
  instead of a framework choice by default.
- **Redis plus Postgres over Kafka:** our volume is a few incidents a minute. Kafka adds
  operational weight and RAM we cannot spare on a laptop (NFR-6); Redis covers the queue and
  Postgres gives durable, queryable history.
- **MCP over hard-coded tools:** tools become separate servers with typed schemas that any agent
  or model can discover, they can be tested on their own, and they can be reused by other MCP
  clients.
- **OpenTelemetry over vendor SDKs:** one vendor-neutral standard for traces and metrics, so we
  can send data to Grafana Tempo locally or any backend later without code changes.

## Alternatives considered
| Option | Why not |
| --- | --- |
| OpenAI or Anthropic as the default model | Higher cost per incident for this project; still supported through the port |
| LangGraph or CrewAI only | Hides the control flow we want to show and test; kept as a comparison |
| Kafka or RabbitMQ | More moving parts and memory than the workload needs |
| Direct SDK calls for each tool | Tool logic coupled to each agent; no shared schema |
| A vendor APM SDK | Locks telemetry to one vendor |

## Consequences
- We depend on Groq's availability and rate limits; the LLM adapter needs retries, timeouts and
  a fallback model.
- We own the orchestrator's correctness, so it needs thorough unit tests.
- Postgres and Redis must run in Docker for integration tests (Testcontainers).
