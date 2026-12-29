# One-VM deployment (UML deployment diagram)

What `make deploy-up` starts on one Linux VM ([ADR-0020](../adr/0020-one-vm-docker-compose-deploy.md),
[docs/deploy.md](../deploy.md)): everything in the [demo deployment](deployment-demo.md) plus
IncidentPilot itself. Every port is published on 127.0.0.1 only, except the optional public proxy
(`PUBLIC=1`, [ADR-0035](../adr/0035-public-read-only-run-page.md)).

```mermaid
flowchart LR
    ci[[GitHub Actions: successful main CI]]
    ssm[[AWS Systems Manager]]
    you([You, over an SSH tunnel])
    groq[[Groq LLM API]]
    visitor([Anyone with a run id])
    vercel[[Vercel: launch, account and run pages]]
    cognito[[Amazon Cognito: passwords, email codes]]
    sentry[[Sentry: grouped errors]]

    subgraph vm[Linux VM: compose.yaml + compose.deploy.yaml]
        subgraph demo[Demo services]
            gw[gateway :8080]
            svc[orders, payments, inventory]
        end
        subgraph obs[Observability]
            prom[(Prometheus :9090)]
            am[Alertmanager :9093]
            loki[(Loki :3100)]
            alloy[Alloy log shipper]
            graf[Grafana :3000]
            jaeger[(Jaeger :16686<br/>OTLP :4318)]
        end
        subgraph ip[IncidentPilot: one image]
            api[api :8800<br/>migrations at start]
            worker[worker<br/>MCP tool servers as child processes]
        end
        proxy[proxy: Caddy :443<br/>only with compose.public.yaml]
        files[[../incidentpilot-backups on the VM]]
        subgraph data[Network data: no way out to the internet]
            backup[backup: pg_dump every day,<br/>restored into a scratch database]
            pg[(Postgres + pgvector<br/>runs, documents)]
            redis[(Redis<br/>run queue)]
        end
        repo[[this checkout at /repo]]
        sock[[docker.sock<br/>only with compose.fixes.yaml]]
    end

    ci -. "optional, OIDC role" .-> ssm
    ssm -. "deploy tested commit, verify Compose" .-> repo
    visitor --> vercel
    vercel -- "run reads, capped demo, accounts, HTTPS" --> proxy
    proxy -- "listed routes only" --> api
    api -. "sign-up, sign-in (optional)" .-> cognito
    vercel -. "browser errors (optional)" .-> sentry
    api -. "errors (optional)" .-> sentry
    worker -. "errors (optional)" .-> sentry
    you --> graf
    you --> api
    you --> jaeger
    gw --> svc
    prom -- "scrape" --> demo
    alloy -- "push logs" --> loki
    prom -- "firing alerts" --> am
    am -- "webhook, bearer secret" --> api
    api -- "queue" --> redis
    api --> pg
    backup -- "dump, test restore" --> pg
    backup --> files
    worker -- "claim runs" --> redis
    worker -- "checkpoints, incident memory" --> pg
    worker -- "PromQL, LogQL, alerts" --> obs
    worker -- "git log, diffs, runbooks" --> repo
    worker -. "fix sandbox" .-> sock
    api -. "checks a visitor's own key" .-> groq
    worker -- "LLM calls" --> groq
    api -- "spans" --> jaeger
    worker -- "spans" --> jaeger
```

The API and the worker run the same image (`Dockerfile`) with different commands, as a
non-root user. The worker waits for the API to be healthy, so migrations run once before it
starts. Only they and the backups are on the databases' network
([ADR-0066](../adr/0066-a-closed-network-for-the-databases.md)). `alert-sink` is left out (profile `alert-sink`): Alertmanager sends to the API instead.
A unit test checks the ports, the wiring and that the memory limits fit a 4 GB VM with 2 GB of
swap.
