# A recent commit broke a service

Alerts: HighErrorRate, HighLatency
Category: code_change

## Symptoms
Errors or latency start right after a deploy of one service, and no fault, config or resource
change explains them. The errors often name a function changed in the last commits.

## Check
- List the service's recent commits with `recent_commits(service, since)` from about an hour
  before the alert started.
- Read each candidate with `show_diff(commit)`. Look for changed validation, units (percent
  versus fraction), loops around database or HTTP calls, and new exceptions.
- Match the exception text in the logs (`search_logs` with `|= "unhandled error"`) to the
  changed lines with `search_code`.

## Likely causes
- A changed check rejects values that are still valid in production config.
- A loop issues one query per item (an N+1 pattern), so each request makes many slow calls.

## Fix
Revert the bad commit and redeploy the service, then fix forward with a test that covers the
production config value or the query count.

## Verify
The 5xx rate (`http_requests_total` with `status=~"5.."`) or the p95 of
`http_request_duration_seconds` returns to its level before the deploy within a few minutes.
