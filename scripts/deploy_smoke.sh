#!/usr/bin/env bash
# Checks a running one-VM deploy (`make deploy-up`, docs/deploy.md) without calling the LLM:
# the API answers, the worker stays up, git can read the mounted checkout, Alertmanager can
# reach the API's webhook with the shared secret, Postgres indexes the runbooks, and no port is
# open beyond 127.0.0.1.
set -euo pipefail

COMPOSE=(docker compose -f compose.yaml -f compose.deploy.yaml)
API=${API:-http://127.0.0.1:8800}
secret=$(sed -n 's/^INCIDENTPILOT_WEBHOOK_SECRET=//p' .env | tail -n 1)
[ -n "$secret" ] || { echo "INCIDENTPILOT_WEBHOOK_SECRET is not set in .env"; exit 1; }

check() { printf '%-58s' "$1"; }
ok() { echo "ok${1:+ ($1)}"; }

check "API health on $API"
curl -fsS "$API/healthz" >/dev/null && ok

check "worker running and not restarting"
sleep "${SETTLE_S:-10}"
state=$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$("${COMPOSE[@]}" ps -q worker)")
[ "$state" = "running 0" ] || { echo "worker is '$state'"; "${COMPOSE[@]}" logs --tail=50 worker; exit 1; }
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

check "runbooks indexed in Postgres (pgvector)"
indexed=$("${COMPOSE[@]}" exec -T worker python -m incidentpilot index 2>&1 | tail -n 1)
case "$indexed" in "indexed 0 "*|"") echo "$indexed"; exit 1 ;; esac
ok "$indexed"

check "no port published beyond 127.0.0.1"
open=$("${COMPOSE[@]}" ps --format '{{.Name}} {{.Ports}}' | grep -E '0\.0\.0\.0:|\[::\]:' || true)
[ -z "$open" ] || { echo; echo "$open"; exit 1; }
ok

echo "deploy smoke test passed"
