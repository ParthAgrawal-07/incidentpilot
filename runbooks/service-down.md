# A service is down

Alerts: ServiceDown
Category: availability

## Symptoms
Prometheus cannot scrape the service (`up == 0`). Its callers log "call to <target> failed"
with reason "error" and return 502.

## Check
- `up{job="demo"}` for every service: which one is 0, and since when.
- Whether the container is running, restarting or stopped.
- Its last log lines before it went quiet, and its memory just before (see memory-growth).

## Likely causes
- The container was stopped or crashed.
- It was killed for using too much memory.

## Fix
Start the service again. If it crashes again, read its last logs before restarting a second
time.

## Verify
`up` is 1 again, ServiceDown resolves, and callers' dependency errors stop.
