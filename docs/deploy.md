# Deploy on one VM

IncidentPilot and everything it investigates run on one Linux VM with Docker Compose
([ADR-0020](adr/0020-one-vm-docker-compose-deploy.md), diagram:
[deployment-vm.md](architecture/deployment-vm.md)). The steps below use Oracle Cloud's Always
Free Ampere VM; any Linux VM with 2 CPUs, 8 GB of RAM or more, and Docker works the same way.

## 1. Create the VM

On Oracle Cloud, create a compute instance with the `VM.Standard.A1.Flex` shape, 2 OCPUs and
12 GB of memory (the Always Free allowance since June 2026), an Ubuntu image and your SSH key.
Leave the network's ingress rules at SSH (port 22) only: nothing else needs to be reachable.

Oracle may reclaim an Always Free VM that stays under 20% CPU, network and memory for 7 days.
Running the load generator now and then (`make demo-load`, needs uv) keeps it busy.

Without Oracle: Azure for Students gives $100 of credit for 12 months with no card; a VM
with 2 vCPUs and 8 GB is enough.

## 2. Install Docker and get the code

Install Docker Engine with the Compose plugin from Docker's own apt repository
(docs.docker.com, "Install Docker Engine on Ubuntu"). Compose must be v2.24 or newer, because
the deploy files use `!override`. Then:

```bash
sudo usermod -aG docker "$USER"   # log out and back in afterwards
sudo apt-get install -y make git
git clone https://github.com/ParthAgrawal-07/incidentpilot.git
cd incidentpilot
docker compose version             # v2.24 or newer
```

## 3. Fill in .env

```bash
cp .env.example .env
```

Set these in `.env` (it is git-ignored and never leaves the VM):

| Variable | What to put |
| --- | --- |
| `GROQ_API_KEY` | your Groq key |
| `INCIDENTPILOT_WEBHOOK_SECRET` | `openssl rand -hex 24`; Alertmanager sends it to the API |
| `POSTGRES_PASSWORD` | `openssl rand -hex 24` (hex, so it is safe inside a URL) |
| `GRAFANA_ADMIN_PASSWORD` | a password for Grafana's admin user |

Leave `INCIDENTPILOT_DATABASE_URL` and `INCIDENTPILOT_REDIS_URL` as they are: the deploy sets
them to its own Postgres and Redis.

## 4. Start it and check it

```bash
make deploy-up      # builds the images and waits until every container is healthy
make deploy-smoke   # API, worker, git checkout, webhook, Alertmanager, runbook index, ports
```

`make deploy-smoke` calls no LLM. It also indexes the runbooks; run `make deploy-index` again
later to add resolved incidents to hybrid search.

## 5. Use it from your laptop

Every port is on the VM's 127.0.0.1, so open an SSH tunnel:

```bash
ssh -N -L 3000:localhost:3000 -L 8800:localhost:8800 -L 8080:localhost:8080 ubuntu@<vm-ip>
```

Then Grafana is at http://localhost:3000, the API docs at http://localhost:8800/docs and the
demo gateway at http://localhost:8080. To watch a real investigation, break a demo service
(see [demo/README.md](../demo/README.md)) and wait for the alert, or follow the logs with
`make deploy-logs`.

## Fix proposals (optional)

Fix proposals (IP-16) need the sandbox image, an approval token and, for draft PRs, a GitHub
token. They also give the worker the Docker socket, which is root on the VM, so turn them on
only on a VM you use alone.

```bash
make sandbox-image
# in .env: INCIDENTPILOT_APPROVAL_TOKEN, and optionally
#          INCIDENTPILOT_GITHUB_TOKEN and INCIDENTPILOT_GITHUB_REPO=owner/name
make deploy-up FIXES=1
```

With `FIXES=1` the API runs as your VM user and commits approved fixes in this checkout (or
pushes them as draft PRs when the GitHub settings are set).

## Update, stop, back up

```bash
git pull && make deploy-up        # rebuilds what changed; migrations run at API start
make deploy-down                  # stops everything; the data volumes stay
docker compose -f compose.yaml -f compose.deploy.yaml exec -T postgres \
  pg_dump -U incidentpilot incidentpilot > backup.sql
```
