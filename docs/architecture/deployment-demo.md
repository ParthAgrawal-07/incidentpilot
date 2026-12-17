# Demo deployment (UML deployment diagram)

What `make up` starts: the demo services (IP-3) and the observability stack (IP-4).

```mermaid
flowchart LR
    user([Load generator<br/>or curl])
    eng([You in a browser])

    subgraph host[Docker host: compose project incidentpilot]
        subgraph demo[Demo services]
            gw[gateway :8080]
            ord[orders :8081]
            pay[payments :8082]
            inv[inventory :8083]
        end
        subgraph obs[Observability]
            prom[(Prometheus :9090)]
            am[Alertmanager :9093]
            loki[(Loki :3100)]
            alloy[Alloy log shipper]
            graf[Grafana :3000]
            jaeger[(Jaeger :16686<br/>OTLP :4318)]
        end
        sink[alert-sink :9000<br/>stand-in for IncidentPilot]
        sock[[docker.sock]]
    end

    user -- "GET /checkout" --> gw
    gw -- "POST /orders" --> ord
    ord -- "GET /stock/{item}" --> inv
    ord -- "POST /charge" --> pay
    prom -- "scrape /metrics every 5s" --> demo
    prom -- "firing alerts" --> am
    am -- "webhook ALERT_WEBHOOK_URL" --> sink
    alloy -- "read container logs" --> sock
    alloy -- "push JSON logs" --> loki
    graf -- "PromQL" --> prom
    graf -- "LogQL" --> loki
    eng --> graf
    eng --> jaeger
```

Each demo container runs the same image (`demo/Dockerfile`, `SERVICE` build arg), listens on 8000
inside the network, has a 256 MB memory limit and a health check on `/health`. Every container
has a memory limit, and the limits add up to under 6 GB (a unit test checks the sum).

## Demo service internals (UML component view)

```mermaid
flowchart TB
    subgraph svc[One demo service]
        routes[Business routes<br/>e.g. POST /charge]
        mw[Middleware: trace id, injected latency,<br/>error rate, memory leak, metrics, JSON log]
        admin[/health, /metrics,<br/>/inject-fault, /clear-faults/]
        ctx[ServiceContext: config with bad_config override,<br/>simulated DB query, downstream call with timeout]
        fi[FaultInjector: active faults with expiry]
    end
    mw --> routes
    routes --> ctx
    ctx --> fi
    mw --> fi
    admin --> fi
```
