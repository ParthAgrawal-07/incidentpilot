# Calls between two services time out

Alerts: HighErrorRate
Category: network

## Symptoms
One service returns 504 and logs "call to <target> failed" with reason "timeout", while the
target's own metrics stay healthy.

## Check
- `sum by (service, target, reason) (rate(dependency_errors_total[1m]))`: a rise with
  `reason="timeout"` for one pair of services.
- The target's own request rate and latency. If the target is healthy and receives fewer
  requests, the calls are not arriving: the problem is the link, not the target.
- The caller's timeout setting (2 s in the demo).

## Likely causes
- Network trouble or a firewall between the two services.
- A target that accepts connections but never answers.

## Fix
Restore the link (network, DNS, service address). Raising the timeout only hides the problem.

## Verify
`dependency_errors_total` with `reason="timeout"` stops rising and the caller's 504s stop.
