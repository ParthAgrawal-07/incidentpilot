#!/usr/bin/env bash
# End-to-end check of the observability stack (run after `make up`):
#   1. Prometheus scrapes all 4 demo services.
#   2. Loki has received JSON logs from the demo services.
#   3. An injected fault reaches the alert sink as a firing alert within 2 minutes.
#   4. The whole stack uses less than 6 GB of RAM.
set -euo pipefail

PROM=${PROM:-http://localhost:9090}
LOKI=${LOKI:-http://localhost:3100}
SINK=${SINK:-http://localhost:9000}
GATEWAY=${GATEWAY:-http://localhost:8080}
PAYMENTS=${PAYMENTS:-http://localhost:8082}

wait_for() {  # wait_for <seconds> <description> <command...>
  local deadline=$((SECONDS + $1)) what=$2
  shift 2
  until "$@" >/dev/null 2>&1; do
    if ((SECONDS > deadline)); then echo "FAIL: $what"; return 1; fi
    sleep 3
  done
  echo "ok: $what"
}

targets_up() {
  [ "$(curl -fsS "$PROM/api/v1/query" --data-urlencode 'query=sum(up{job="demo"})' |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["result"][0]["value"][1])')" = 4 ]
}

loki_has_logs() {
  curl -fsS -G "$LOKI/loki/api/v1/query_range" --data-urlencode 'query={job="demo"}' \
    --data-urlencode 'limit=5' |
    python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)["data"]["result"] else 1)'
}

alert_fired() {
  curl -fsS "$SINK/alerts" | python3 -c '
import json, sys
alerts = [a for e in json.load(sys.stdin) for a in e["payload"].get("alerts", [])]
sys.exit(0 if any(a["labels"].get("alertname") == "HighErrorRate"
                  and a["labels"].get("service") == "payments"
                  and a["status"] == "firing" for a in alerts) else 1)'
}

traffic() { for _ in $(seq 1 200); do curl -s -o /dev/null "$GATEWAY/checkout"; sleep 0.2; done; }

wait_for 90 "Prometheus scrapes 4 demo services" targets_up
curl -s -o /dev/null "$GATEWAY/checkout"
wait_for 90 "Loki receives demo logs" loki_has_logs

curl -fsS -X DELETE "$SINK/alerts" >/dev/null
curl -fsS -X POST "$PAYMENTS/inject-fault" -H 'content-type: application/json' \
  -d '{"type":"error_rate","params":{"rate":0.5},"duration_s":180}' >/dev/null
traffic &
TRAFFIC=$!
start=$SECONDS
wait_for 120 "HighErrorRate for payments reaches the alert sink" alert_fired
echo "   alert arrived after $((SECONDS - start)) s"
kill "$TRAFFIC" 2>/dev/null || true
curl -fsS -X POST "$PAYMENTS/clear-faults" >/dev/null

used_mib=$(docker stats --no-stream --format '{{.MemUsage}}' | python3 -c '
import re, sys
units = {"B": 1 / 2**20, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024}
total = 0.0
for line in sys.stdin:
    value, unit = re.match(r"([\d.]+)(\w+)", line.split("/")[0].strip()).groups()
    total += float(value) * units[unit]
print(int(total))')
echo "stack memory in use: ${used_mib} MiB"
[ "$used_mib" -lt 6144 ]
echo "observability smoke test passed"
