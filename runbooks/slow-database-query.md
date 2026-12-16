# A database query became slow

Alerts: HighLatency
Category: database

## Symptoms
A service's request latency follows one query's latency. Logs show "slow query" warnings with
the query name and how long it took.

## Check
- `histogram_quantile(0.95, sum by (query, le) (rate(db_query_duration_seconds_bucket[1m])))`
  for the service: which query slowed down, and when.
- Search the logs for "slow query".
- Look for a recent commit that changed the query or how often it runs (see bad-deploy).

## Likely causes
- A missing index or a table that grew.
- Lock contention or an overloaded database.

## Fix
Add the index or rewrite the query; relieve the load on the database. Roll back if a deploy
changed the query.

## Verify
The query's p95 returns to normal, the "slow query" warnings stop and HighLatency resolves.
