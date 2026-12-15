# Errors in the gateway or orders that come from further down

Alerts: HighErrorRate, HighLatency
Category: application

## Symptoms
The gateway or orders alert with 502 or 504 responses, while their own handlers log
"call to <target> failed" rather than "unhandled error".

## Check
- Count `dependency_errors_total` by `service`, `target` and `reason`. The `target` with the
  most errors is where to look next.
- Compare with the target's own `http_requests_total` 5xx rate and latency.
- Follow one trace id through the logs of every service to see where it first failed.

## Likely causes
- The target service is failing, slow or down; the caller is healthy.
- The link between the two is broken (see dependency-timeout).

## Fix
Fix the downstream service, not the caller. Do not restart the gateway or orders: it hides
the evidence and does not help.

## Verify
`dependency_errors_total` stops rising and the caller's 502 and 504 responses stop.
