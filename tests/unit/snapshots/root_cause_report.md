# Root cause report

## In short

- **What happened:** Payments started failing after a recent change to its code.
- **What to do:** Look at the recent change to payments and roll it back if it matches.
- **How sure:** Fairly sure: check the evidence before acting.

**Root cause:** Commit abc123 removed the database pool timeout an hour before the alert.

- Service: payments
- Category: code_change
- Confidence: 0.62 (medium certainty)
  - no metric or log signal was found to check the claim against
  - 2 independent sources back it

## Supporting evidence

- [git] `commit:abc123` Removed pool timeout setting
- [deploys] `deploy:42` payments v2.3.1 deployed

## Other verified findings

- Payments logged database timeouts from 20:00. (confidence 0.70)
- Latency rose. (confidence 0.95)

## Why this ranking

- Commit abc123 removed the database pool timeout an hour before the alert. (score 5.40): role not given (+2); names a code_change fault (+0.5); 2 independent source(s) (+2)
- Payments logged database timeouts from 20:00. (score 4.20): role not given (+2); names a database fault (+0.5); 1 independent source(s) (+1)
- Latency rose. (score 3.95): role not given (+2); 1 independent source(s) (+1)

## Timeline

- 2026-12-15T19:00:00+00:00 [git] `commit:abc123` Removed pool timeout setting
- 2026-12-15T19:15:00+00:00 [deploys] `deploy:42` payments v2.3.1 deployed
- 2026-12-15T20:00:00+00:00 [loki] `log:1` ERROR db timeout
- 2026-12-15T20:00:00+00:00 [loki] `metric:1` x

## Rejected claims

- The network was down. (rejected: cites evidence log:404 that is not in the run's evidence store)
