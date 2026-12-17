# ADR-0020: Deploy on one VM with Docker Compose

- **Status:** proposed
- **Date:** 2026-12-17
- **Story:** none (deployment, asked for after Sprint 4)

## Context
IncidentPilot needs somewhere to run beyond a laptop. What it runs with is fixed by earlier
decisions: the demo services and the observability stack it investigates (ADR-0004, ADR-0005),
Postgres with pgvector and Redis for checkpoints, the run queue and incident memory (ADR-0010,
ADR-0019), an API and a worker, and, for fix proposals, a Docker daemon that starts the
sandbox (ADR-0017). That is about fifteen containers that scrape and call each other over a
private network, several of which must run all the time. The budget is a student's: free, or
close to it.

## Decision
Run everything on one Linux VM with Docker Compose. `compose.deploy.yaml` adds the API, the
worker, Postgres (pgvector) and Redis to the existing `compose.yaml`, sends Alertmanager's
alerts to the API's webhook, and publishes every port on 127.0.0.1 only; people reach Grafana
and the API over an SSH tunnel. One image (`Dockerfile`) serves the API and the worker. Fix
proposals are a separate overlay, `compose.fixes.yaml`, because they give the worker the
Docker socket. The suggested host is Oracle Cloud's Always Free Ampere VM (2 OCPUs, 12 GB);
the compose memory limits are kept under 10 GB so it fits with room for the OS.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Render (API) + Supabase (Postgres) + Upstash (Redis) + Grafana Cloud | managed, public URL | free web services sleep after 15 min; background workers are paid; the queue's 10 polls a second exhaust Upstash's 500K commands a month in under a day; Grafana Cloud needs auth our tools lack; no Docker for the sandbox; the demo services still need an always-on host | needs about three code changes and still needs a machine |
| Render or Fly for everything | one platform | every service a separate paid instance; no Docker daemon; private networking only on paid plans | cost, and no fix sandbox |
| Kubernetes (k3s on the VM, or a managed cluster) | closer to production | more moving parts than the project needs; the sandbox still needs a Docker or containerd socket | complexity with no gain at this size |
| Expose ports publicly behind a password | no tunnel needed | every run costs Groq quota; Grafana and the API become attack surface | a tunnel is free and closes both |

## Consequences
- `make deploy-up` starts the whole system on a VM; `make deploy-smoke` checks it without the
  LLM, and CI runs both on every PR.
- The deploy has no public URL. A public demo would need a reverse proxy with TLS and auth,
  or the managed split above with its code changes.
- `compose.fixes.yaml` mounts the Docker socket into the worker, which is root on the VM. It
  stays off by default and is meant for a VM only Parth uses.
- Oracle can reclaim an Always Free VM that stays under 20% CPU, network and memory for 7
  days, so an idle deploy may need re-creating; the data lives in named volumes on that VM.
