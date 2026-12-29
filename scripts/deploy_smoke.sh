#!/usr/bin/env bash
# Checks a running one-VM deploy (`make deploy-up`, docs/deploy.md) without calling the LLM:
# the API answers, the worker stays up, git can read the mounted checkout, Alertmanager can
# reach the API's webhook with the shared secret, Prometheus scrapes the API, a tested backup
# exists, Postgres indexes the runbooks, a span from the app reaches Jaeger under its run's trace
# id, a run event written by the worker can be read by the API, the run page is served, and no
# port but the public proxy's (ADR-0035) is open beyond 127.0.0.1.
set -euo pipefail

COMPOSE=(docker compose -f compose.yaml -f compose.deploy.yaml)
API=${API:-http://127.0.0.1:8800}
secret=$(sed -n 's/^INCIDENTPILOT_WEBHOOK_SECRET=//p' .env | tail -n 1)
[ -n "$secret" ] || { echo "INCIDENTPILOT_WEBHOOK_SECRET is not set in .env"; exit 1; }

check() { printf '%-58s' "$1"; }
ok() { echo "ok${1:+ ($1)}"; }

check "API health on $API"
curl -fsS --max-time 10 "$API/healthz" >/dev/null
ok

check "worker healthy and not restarting"
sleep "${SETTLE_S:-10}"
state=$(docker inspect -f '{{.State.Health.Status}} {{.RestartCount}}' "$("${COMPOSE[@]}" ps -q worker)")
[ "$state" = "healthy 0" ] || { echo "worker is '$state'"; "${COMPOSE[@]}" logs --tail=50 worker; exit 1; }
ok

check "git reads the checkout mounted at /repo"
head=$("${COMPOSE[@]}" exec -T worker git -C /repo log -1 --format=%h)
ok "$head"

check "webhook refuses a wrong secret"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/v1/webhooks/alertmanager" \
  -H 'Authorization: Bearer wrong' -H 'content-type: application/json' -d '{}')
[ "$code" = 401 ] || { echo "got HTTP $code"; exit 1; }
ok

check "webhook takes a resolved alert with the secret"
payload='{"version":"4","status":"resolved","alerts":[{"status":"resolved",
 "labels":{"alertname":"HighErrorRate","service":"payments","severity":"critical"},
 "annotations":{"summary":"deploy smoke test"},"startsAt":"2026-01-01T00:00:00Z",
 "fingerprint":"deploy-smoke"}]}'
ignored=$(curl -fsS -X POST "$API/v1/webhooks/alertmanager" -H "Authorization: Bearer $secret" \
  -H 'content-type: application/json' -d "$payload" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["alerts"][0]["ignored"])')
[ "$ignored" = resolved ] || { echo "got '$ignored'"; exit 1; }
ok

check "Alertmanager sends alerts to the API"
"${COMPOSE[@]}" exec -T alertmanager grep -q 'http://api:8800/v1/webhooks/alertmanager' \
  /tmp/alertmanager.yml
"${COMPOSE[@]}" exec -T alertmanager wget -qO- http://api:8800/healthz >/dev/null
ok

check "Prometheus scrapes the API for its p95 latency"
for _ in $(seq 1 30); do
  up=$("${COMPOSE[@]}" exec -T prometheus wget -qO- \
    'http://127.0.0.1:9090/api/v1/query?query=up%7Bjob%3D%22incidentpilot%22%7D' \
    | python3 -c 'import json,sys; print(sum(r["value"][1] == "1" for r in json.load(sys.stdin)["data"]["result"]))')
  [ "$up" -ge 1 ] && break
  sleep 2
done
[ "$up" -ge 1 ] || { echo "no API process is up in Prometheus"; exit 1; }
ok "$up up"

check "a tested backup of Postgres is there"
"${COMPOSE[@]}" exec -T backup backup.sh healthy || { "${COMPOSE[@]}" logs --tail=20 backup; exit 1; }
ok "$("${COMPOSE[@]}" exec -T backup backup.sh list | head -n 1)"

check "the databases have no way out, and the shop cannot reach them"
if "${COMPOSE[@]}" exec -T postgres timeout 5 bash -c '</dev/tcp/1.1.1.1/443' 2>/dev/null; then
  echo "Postgres can reach the internet"; exit 1
fi
"${COMPOSE[@]}" exec -T gateway python -c '
import socket, sys
for name in ("postgres", "redis"):
    try:
        socket.getaddrinfo(name, None)
    except OSError:
        continue
    sys.exit(f"the shop can find {name}")'
ok

check "nobody changed the audit log"
sealed=$("${COMPOSE[@]}" exec -T api python -m incidentpilot audit | tail -n 1)
case "$sealed" in *"none changed"*) ok "${sealed%%,*}" ;; *) echo "$sealed"; exit 1 ;; esac

check "runbooks indexed in Postgres (pgvector)"
indexed=$("${COMPOSE[@]}" exec -T worker python -m incidentpilot index 2>&1 | tail -n 1)
case "$indexed" in "indexed 0 "*|"") echo "$indexed"; exit 1 ;; esac
ok "$indexed"

check "a run span reaches Jaeger under the run's trace id"
trace=$("${COMPOSE[@]}" exec -T worker python -c '
from uuid import uuid4
from incidentpilot.adapters.tracing import tracing
from incidentpilot.orchestrator.tracing import run_span
run_id = uuid4()
with tracing("http://jaeger:4318", "incidentpilot-smoke"), run_span(run_id, "deploy smoke"):
    pass
print(run_id.hex)' | tail -n 1)
for _ in $(seq 1 15); do
  found=$(curl -fsS "${JAEGER:-http://127.0.0.1:16686}/api/traces/$trace" 2>/dev/null \
    | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"][0]["spans"]))' \
    2>/dev/null || true)
  [ -n "$found" ] && break
  sleep 2
done
[ -n "$found" ] || { echo "trace $trace not in Jaeger"; exit 1; }
ok "trace $trace"

check "a run event from the worker can be read by the API"
run=$("${COMPOSE[@]}" exec -T worker python -c '
import asyncio
from datetime import UTC, datetime
from uuid import uuid4
from incidentpilot.bootstrap import event_log
from incidentpilot.config import Settings
from incidentpilot.domain.events import StepStarted
from redis.asyncio import Redis
async def main() -> None:
    settings = Settings()
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    run_id = uuid4()
    now = datetime.now(UTC)
    await event_log(redis, settings).publish(
        StepStarted(run_id=run_id, at=now, step_id="deploy-smoke", attempt=1))
    await redis.aclose()
    print(run_id)
asyncio.run(main())' | tail -n 1)
seen=$("${COMPOSE[@]}" exec -T api python -c '
import asyncio, sys
from uuid import UUID
from incidentpilot.bootstrap import event_log
from incidentpilot.config import Settings
from redis.asyncio import Redis
async def main() -> None:
    settings = Settings()
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    found = await event_log(redis, settings).read(UUID(sys.argv[1]), wait_s=5)
    await redis.aclose()
    print(" ".join(logged.event.kind for logged in found))
asyncio.run(main())' "$run" | tail -n 1)
[ "$seen" = step_started ] || { echo "API read '$seen' for run $run"; exit 1; }
ok "run $run"

check "run page served with its content security policy"
csp=$(curl -fsS -D - -o /dev/null "$API/ui" | tr -d '\r' | sed -n 's/^[Cc]ontent-[Ss]ecurity-[Pp]olicy: //p')
case "$csp" in *"default-src 'none'"*) ok ;; *) echo "got '$csp'"; exit 1 ;; esac

check "only the public proxy is published beyond 127.0.0.1"
open=$("${COMPOSE[@]}" ps --format '{{.Name}} {{.Ports}}' | grep -E '0\.0\.0\.0:|\[::\]:' | grep -v '^incidentpilot-proxy-' || true)
[ -z "$open" ] || { echo; echo "$open"; exit 1; }
ok

echo "deploy smoke test passed"
