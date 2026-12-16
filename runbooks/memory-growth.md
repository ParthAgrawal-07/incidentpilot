# Memory keeps growing

Alerts: MemoryGrowth
Category: resource

## Symptoms
`process_resident_memory_bytes` of one service climbs steadily with traffic and does not fall
back. Near the 256 MiB container limit the container is killed and restarts, which shows as a
short ServiceDown and a drop in memory.

## Check
- Plot `process_resident_memory_bytes{service="<name>"}` and its `deriv` over 10 minutes.
- Compare the growth with the request rate: growth that tracks traffic means something is
  kept per request.
- Look for container restarts (a sawtooth in memory, a gap in `up`).

## Likely causes
- A cache or list that keeps an entry per request and is never trimmed.
- Large responses held after the request ends.

## Fix
Restart the service to stop the immediate risk, then find what is kept per request and bound
or remove it.

## Verify
Memory stays flat under steady load for at least 10 minutes and MemoryGrowth resolves.
