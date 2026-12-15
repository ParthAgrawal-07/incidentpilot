# Demo deployment (UML deployment diagram)

What `make demo-up` starts. IP-4 adds the observability stack to this picture.

```mermaid
flowchart LR
    user([Load generator<br/>or curl])

    subgraph host[Docker host: compose project incidentpilot-demo]
        subgraph gw[container: gateway :8080]
            gwapp[demo.services.gateway]
        end
        subgraph ord[container: orders :8081]
            ordapp[demo.services.orders]
        end
        subgraph pay[container: payments :8082]
            payapp[demo.services.payments]
        end
        subgraph inv[container: inventory :8083]
            invapp[demo.services.inventory]
        end
    end

    user -- "GET /checkout" --> gwapp
    gwapp -- "POST /orders" --> ordapp
    ordapp -- "GET /stock/{item}" --> invapp
    ordapp -- "POST /charge" --> payapp
```

Every container runs the same image (`demo/Dockerfile`, `SERVICE` build arg), listens on 8000
inside the network, has a 256 MB memory limit and a health check on `/health`.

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
