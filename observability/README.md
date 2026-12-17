# Observability stack

Started with everything else by `make up` from the repo root.

| Tool | URL | What it does |
| --- | --- | --- |
| Grafana | http://localhost:3000 | One dashboard per demo service (folder "IncidentPilot demo"); anonymous view, admin password from `GRAFANA_ADMIN_PASSWORD` (default `admin`) |
| Prometheus | http://localhost:9090 | Scrapes demo services every 5 s; alert rules in `prometheus/rules/` |
| Alertmanager | http://localhost:9093 | Sends alert webhooks to `ALERT_WEBHOOK_URL` |
| Loki | http://localhost:3100 | Logs, shipped by Alloy from containers labelled `incidentpilot.demo=true` |
| Jaeger | http://localhost:16686 | Traces of IncidentPilot runs (ADR-0023); OTLP over HTTP on :4318, kept in memory |
| alert-sink | http://localhost:9000/alerts | Records webhook payloads (stand-in for IncidentPilot) |

## Alerts
| Alert | Fires when | Severity |
| --- | --- | --- |
| ServiceDown | a demo service can't be scraped for 30 s | critical |
| HighErrorRate | over 5% of a service's requests return 5xx for 30 s | critical |
| HighLatency | a service's p95 latency is over 500 ms for 30 s | warning |
| MemoryGrowth | resident memory is over 150 MiB, or grows faster than 512 KiB/s, for 30 s | warning |

Send alerts somewhere else:
```bash
ALERT_WEBHOOK_URL=http://host.docker.internal:8000/alerts make up
```

## Checks
```bash
make obs-check     # promtool config check + alert rule unit tests, amtool config check
make up && make obs-smoke   # scrapes, logs, an alert within 2 minutes, total RAM under 6 GB
make dashboards    # regenerate Grafana JSON after editing tools/gen_dashboards.py
```
