# High error rate in one service

Alerts: HighErrorRate
Category: application

## Symptoms
One service returns HTTP 500 on part of its requests and logs "unhandled error". Services that
call it return 502, so the gateway and orders may alert too.

## Check
- Find the first service in the call chain (gateway, orders, payments, inventory) whose own
  5xx rate rose: `sum by (service) (rate(http_requests_total{status=~"5.."}[1m]))`.
- Read its error logs: `{service="<name>"} |= "unhandled error"`.
- Check whether its callers' errors are `dependency_errors_total` on that service: those are
  consequences, not causes.
- Rule out a recent commit (see the bad-deploy runbook) and a config change (bad-config).

## Likely causes
- A bug that fails some requests with no code or config change in view.
- A dependency the service calls is failing (see dependency-timeout).

## Fix
Restart the failing service if errors started without a change, then capture the exception
and fix the handler. Roll back if a deploy lines up with the start of the errors.

## Verify
The service's 5xx rate drops below 5% and HighErrorRate resolves; callers' 502s stop.
