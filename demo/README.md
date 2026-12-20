# Demo system

Four tiny FastAPI services that exist to be broken. IncidentPilot diagnoses them.

```
gateway (8080) -> orders (8081) -> inventory (8083)
                               \-> payments (8082)
```

```bash
make demo-up      # build and start, waits for health checks
make demo-load    # steady traffic: RPS=5 DURATION=600
make demo-smoke   # end-to-end check with one injected fault
make demo-down
```

## Endpoints on every service
| Endpoint | Purpose |
| --- | --- |
| `GET /health` | liveness |
| `GET /metrics` | Prometheus: `http_requests_total`, `http_errors_total`, `http_request_duration_seconds`, `db_query_duration_seconds`, `dependency_errors_total`, process memory |
| `POST /inject-fault` | `{"type": ..., "params": {...}, "duration_s": 300}` |
| `POST /clear-faults` | remove all faults and free leaked memory |

Business routes: gateway `GET /checkout?item=&qty=`, orders `POST /orders`,
payments `POST /charge`, inventory `GET /stock/{item}`.

## Faults
| Type | Params (default) | Evidence it leaves |
| --- | --- | --- |
| `latency` | `ms` (800) | higher request latency on that service |
| `error_rate` | `rate` (0.5) | 500s and `http_errors_total` |
| `memory_leak` | `mb_per_request` (1) | growing `process_resident_memory_bytes`, then OOM kill at 256 MB |
| `bad_config` | `key` (`fee_percent`), `value` (`-5`) | 500s with a config error in the logs |
| `dependency_timeout` | `target` (`*` or a service name) | 504s and `dependency_errors_total{reason="timeout"}` |
| `slow_query` | `ms` (1500) | `db_query_duration_seconds` and "slow query" warnings |
| `quiet_logs` | none | none: the service writes no log lines (as if log shipping broke) |
| `quiet_metrics` | none | none: `/metrics` answers with no samples, so `up` stays 1 and no alert fires on it |
| `log_noise` | `message` (`cache refresh failed: connection reset`), `rate` (0.5) | misleading error lines; the service still answers normally |

Example:
```bash
curl -X POST localhost:8082/inject-fault -H 'content-type: application/json' \
  -d '{"type":"error_rate","params":{"rate":0.3},"duration_s":120}'
```

Logs are one JSON object per line with `ts`, `level`, `service`, `trace_id`, `message`.
Only parameters listed for that fault type are accepted. Rates must be between 0 and 1.
Delays and memory sizes must be finite and non-negative. A single allocation is limited to
the demo container size (256 MiB). Invalid controls return HTTP 422 and leave active faults
unchanged. The service still accepts deliberately invalid configuration values for `bad_config`.

Active faults are never logged or exported as metrics (see ADR-0004).
