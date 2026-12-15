# A service is slow

Alerts: HighLatency
Category: application

## Symptoms
The p95 of `http_request_duration_seconds` for one service is above 500 ms. Callers slow down
with it because they wait on the response.

## Check
- Find the slowest service lowest in the call chain:
  `histogram_quantile(0.95, sum by (service, le) (rate(http_request_duration_seconds_bucket[1m])))`.
- Compare with its database time, `db_query_duration_seconds`. If queries are fast, the delay is
  in request handling; if they are slow, see slow-database-query.
- Look for recent commits that added calls inside loops (see bad-deploy).

## Likely causes
- Extra work or waiting inside the request handler.
- A slow dependency or a slow query.

## Fix
Remove the extra work or roll back the change that added it. Restarting only helps when the
slowness comes from a stuck process.

## Verify
p95 latency falls below 500 ms and HighLatency resolves; callers recover with it.
