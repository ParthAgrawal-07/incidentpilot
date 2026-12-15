#!/usr/bin/env bash
# Smoke test for the running demo: a checkout works, an injected fault shows up as 5xx,
# and clearing it restores service. Run after `make demo-up`.
set -euo pipefail

GATEWAY=${GATEWAY:-http://localhost:8080}
PAYMENTS=${PAYMENTS:-http://localhost:8082}

status() { curl -s -o /dev/null -w '%{http_code}' "$1"; }

code=$(status "$GATEWAY/checkout")
echo "checkout before fault: $code"
[ "$code" = 200 ]

curl -fsS -X POST "$PAYMENTS/inject-fault" -H 'content-type: application/json' \
  -d '{"type":"error_rate","params":{"rate":1.0},"duration_s":60}' >/dev/null
code=$(status "$GATEWAY/checkout")
echo "checkout with payments error_rate=1.0: $code"
[ "$code" -ge 500 ]

curl -fsS -X POST "$PAYMENTS/clear-faults" >/dev/null
code=$(status "$GATEWAY/checkout")
echo "checkout after clear: $code"
[ "$code" = 200 ]

curl -fsS "$PAYMENTS/metrics" | grep 'http_errors_total{method="POST",route="/charge"' >/dev/null
echo "smoke test passed"
