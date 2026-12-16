#!/usr/bin/env bash
# End to end: start the API in local mode, inject a payments fault, send an Alertmanager-style
# webhook, and wait for the investigation report. Needs `make up` (or `make demo-up` plus the
# observability stack) and GROQ_API_KEY in .env. Costs a few cents of Groq usage.
set -euo pipefail

API=${API:-http://127.0.0.1:8800}
PAYMENTS=${PAYMENTS:-http://localhost:8082}
TIMEOUT_S=${TIMEOUT_S:-300}
# A throwaway secret for this run only, unless one is already set.
export INCIDENTPILOT_WEBHOOK_SECRET=${INCIDENTPILOT_WEBHOOK_SECRET:-$(python3 -c 'import secrets; print(secrets.token_hex(24))')}

uv run python -m incidentpilot api --port "${API##*:}" &
api_pid=$!
cleanup() {
  curl -fsS -X POST "$PAYMENTS/clear-faults" >/dev/null || true
  kill "$api_pid" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 60); do curl -fsS "$API/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "$API/healthz" >/dev/null

curl -fsS -X POST "$PAYMENTS/inject-fault" -H 'content-type: application/json' \
  -d '{"type":"error_rate","params":{"rate":0.5},"duration_s":600}' >/dev/null
echo "injected payments error_rate=0.5; waiting 60 s for logs and metrics"
sleep "${WARMUP_S:-60}"

starts=$(date -u -d '-2 minutes' +%Y-%m-%dT%H:%M:%SZ)
payload=$(cat <<JSON
{"version":"4","status":"firing","alerts":[{"status":"firing",
 "labels":{"alertname":"HighErrorRate","service":"payments","severity":"critical"},
 "annotations":{"summary":"payments 5xx rate above 5%"},
 "startsAt":"$starts","fingerprint":"e2e-$(date +%s)"}]}
JSON
)
run_id=$(curl -fsS -X POST "$API/v1/webhooks/alertmanager" \
  -H "Authorization: Bearer $INCIDENTPILOT_WEBHOOK_SECRET" -H 'content-type: application/json' \
  -d "$payload" | python3 -c 'import json,sys; print(json.load(sys.stdin)["alerts"][0]["run_id"])')
echo "run $run_id started"

deadline=$((SECONDS + TIMEOUT_S))
while :; do
  report=$(curl -fsS "$API/v1/runs/$run_id/report")
  complete=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["complete"])' <<<"$report")
  [ "$complete" = True ] && break
  [ $SECONDS -lt $deadline ] || { echo "run did not finish in ${TIMEOUT_S}s"; exit 1; }
  sleep 5
done

python3 - "$report" <<'PY'
import json, sys
report = json.loads(sys.argv[1])
print(f"status: {report['status']}")
cause = report.get("root_cause")
if cause:
    print(f"root cause ({cause['confidence']:.2f}): {cause['claim']}")
    print("evidence: " + ", ".join(e["id"] for e in cause["evidence"]))
sys.exit(0 if report["status"] == "succeeded" and cause else 1)
PY
echo "e2e passed"
