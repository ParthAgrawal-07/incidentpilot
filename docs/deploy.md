# Deploy on one VM

IncidentPilot and everything it investigates run on one Linux VM with Docker Compose
([ADR-0020](adr/0020-one-vm-docker-compose-deploy.md), diagram:
[deployment-vm.md](architecture/deployment-vm.md)). The steps below use an AWS EC2 instance
with an ARM (Graviton) CPU; every image the deploy uses is built for both ARM64 and x86-64, and
CI builds the app on ARM64. Any Linux VM with 2 CPUs, 4 GB of RAM plus swap, and Docker works
the same way.

## 1. Create the EC2 instance

In the EC2 console, pick a region near you (for example Asia Pacific (Mumbai), `ap-south-1`)
and launch an instance with:

| Setting | Value |
| --- | --- |
| AMI | Ubuntu Server 24.04 LTS, 64-bit (Arm) |
| Instance type | `t4g.medium` (2 vCPUs, 4 GB), or `t4g.small` (2 GB) with 4 GB of swap, see below. `t3` (x86) works too but costs more |
| Advanced details, credit specification | **Standard**, so a busy instance slows down instead of costing more |
| Key pair | your SSH key |
| Security group | inbound SSH (port 22) from **My IP** only; nothing else needs to be reachable |
| Storage | 30 GB gp3 |
| IAM instance profile | none for manual releases. [Automatic deployments](#automatic-ec2-deployments) use Systems Manager |
| Advanced details, metadata | IMDSv2 only (**Metadata version: V2 only**), **response hop limit 1** |

The hop limit of 1 keeps the containers from reaching the instance metadata service; the fix
sandbox already runs with no network at all.

The public IP changes when you stop and start the instance; attach an Elastic IP if you want
it to stay. To keep the bill predictable, create a monthly budget with an email alert in
**Billing and Cost Management, Budgets**. Stopping the instance stops the instance charge, but
the disk (and an Elastic IP) are still billed.

Then add 2 GB of swap: the memory limits of all the containers add up to more than 4 GB,
although the whole deploy uses well under 1 GB when idle.

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

On a `t4g.small`, make the swap file 4 GB instead. Measured with the stack capped at 2 CPUs and
1,750 MB: about 830 MB in use when idle and 990 MB during investigations, next to no swap used.

Not on AWS: Oracle Cloud's Always Free `VM.Standard.A1.Flex` (2 OCPUs, 12 GB, Ubuntu) works
with the same steps and needs no swap, but Oracle may reclaim an Always Free VM that stays
idle for 7 days.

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

The repository is private, so the VM needs read access to clone it: add a read-only deploy key
(the repository's Settings, Deploy keys) or sign in with `gh auth login`.

## 3. Fill in .env

```bash
cp .env.example .env
```

Set these in `.env` (it is git-ignored and never leaves the VM):

| Variable | What to put |
| --- | --- |
| `GROQ_API_KEY` | your Groq key |
| `INCIDENTPILOT_WEBHOOK_SECRET` | `openssl rand -hex 24`; Alertmanager sends it to the API |
| `POSTGRES_PASSWORD` | `openssl rand -hex 24` |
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

On Groq's free tier, also set `INCIDENTPILOT_MAX_EVIDENCE=20` and
`INCIDENTPILOT_MAX_EVIDENCE_CHARS=12000` in `.env`; without them Groq refuses requests over 8,000
tokens and runs end as `partial`. The deploy turns on every v2 optimization
(`parallel_early_exit,log_templates,cache`) unless `.env` sets `INCIDENTPILOT_OPTIMIZATIONS`;
set it empty for v1 (ADR-0044). At 16000 a few were still refused.

Long log lines keep both ends, because a Python traceback names the error on its last line. Raise
`INCIDENTPILOT_OBS_MAX_LINE_CHARS` (500) and `INCIDENTPILOT_GUARD_MAX_CHARS` (1500) only if the
middle matters too.

## 5. Use it from your laptop

Every port is on the VM's 127.0.0.1, so open an SSH tunnel:

```bash
ssh -i <your-key.pem> -N -L 3000:localhost:3000 -L 8800:localhost:8800 -L 8080:localhost:8080 \
  -L 16686:localhost:16686 ubuntu@<instance-public-ip>
```

Then Grafana is at http://localhost:3000, the API docs at http://localhost:8800/docs, a run's
live page at http://localhost:8800/ui?run=<run id> (ADR-0024), Jaeger at
http://localhost:16686 (each run's `trace_id` opens its trace, ADR-0023) and the demo gateway
at http://localhost:8080. To watch a real investigation, break a demo service
(see [demo/README.md](../demo/README.md)) and wait for the alert, or follow the logs with
`make deploy-logs`. The "IncidentPilot / API" dashboard in Grafana shows the API's p95 latency, its
errors, and the API's and worker's JSON log lines; filter those by `run_id` to follow one run.

## Public site on Vercel (optional)

This publishes the site in `web/`, a Next.js app ([ADR-0040](adr/0040-the-site-is-a-nextjs-app.md)),
with a live demo, and makes investigations readable by
anyone who has a run's id ([ADR-0035](adr/0035-public-read-only-run-page.md),
[ADR-0036](adr/0036-public-live-demo.md)). Visitors can only pick one of three fixed failures of the
demo shop: one at a time, 20 a day, 3 each. Change the limits with
`INCIDENTPILOT_DEMO_DAILY_LIMIT` and `INCIDENTPILOT_DEMO_VISITOR_LIMIT`; a daily limit of 0 stops
the demo. Groq's free tier has room for about 5 a day. Visitors can also enter their own Groq key
([ADR-0037](adr/0037-visitors-own-groq-key.md)), which does not use yours. With the demo on, Alertmanager's own alerts start no runs. Starting runs from your own
alerts, approvals, the webhook, Grafana and the databases stay private.

1. Give the instance an Elastic IP and open ports 80 and 443 to everyone in its security group.
2. In `.env`, set `PUBLIC_HOST` to a DNS name of that IP. Without a domain, sslip.io works:
   `203-0-113-7.sslip.io` is 203.0.113.7.
3. `make deploy-up PUBLIC=1` adds the Caddy proxy, which gets its own TLS certificate. Pass
   `PUBLIC=1` on later `make deploy-up` and `make deploy-down` calls too.
4. Import the repository in Vercel and set **Root Directory** to `web`. Set the environment variable
   `API_ORIGIN` to `https://<PUBLIC_HOST>`, for builds as well as at run time.

**Accounts (optional, [ADR-0038](adr/0038-accounts-with-cognito.md)).** Create a Cognito user pool
that signs people in by email and verifies the address with a code, and an app client **without** a
secret that allows `ALLOW_USER_PASSWORD_AUTH` and prevents user existence errors. Put its id in
`INCIDENTPILOT_COGNITO_CLIENT_ID` and its region in `INCIDENTPILOT_COGNITO_REGION`. Cognito's own
sender is limited to 50 emails a day; connect Amazon SES for more. Signed-in visitors keep a history of
their demos, so keep the daily [backups](#backups) on.

5. Optional, in Vercel: `SITE_ADDRESS`, such as `https://pilot.example`, when the site has its own domain.
6. Before you let strangers sign up: have the texts in `web/src/app/privacy`, `terms` and `contact` read by
   a lawyer, then set `SITE_OPERATOR` (your legal or business name), `CONTACT_EMAIL` (an address the
   public may see) and `LEGAL_APPROVED_ON` (the date, as `2027-01-31`). All three are needed, and the
   pages do not exist without them ([ADR-0074](adr/0074-legal-pages-only-once-approved.md)).

A run's page is then `https://<project>.vercel.app/run?run=<run id>`.

## More than one worker (optional)

Runs move between workers safely ([ADR-0049](adr/0049-several-workers-and-api-processes.md)).
To run two workers on the VM:

```bash
make deploy-up WORKERS=2
curl -s localhost:8800/readyz   # lists the live workers
```

Each worker can use up to 768 MB, so a second one needs more memory than a t4g.medium has
(for example a t4g.large). A deploy that stops a worker lets its run finish for up to 25 s
and otherwise hands it to the other worker.

## More than one API process (optional)

The API keeps nothing between requests, so any number of copies can answer
([ADR-0056](adr/0056-several-api-processes-behind-a-load-balancer.md)). Two of them behind a load
balancer on the VM:

```bash
echo DEPLOY_APIS=2 >> .env        # .env, so the automatic deploy and every target know
make deploy-up
scripts/balancer_smoke.sh         # kills one copy and checks that no request fails
```

The balancer (Caddy, `Caddyfile.balanced`) takes over `127.0.0.1:8800`, and the public proxy goes
through it. `DEPLOY_WORKERS=2` works the same way. Each copy can use up to 768 MB, so this too needs
more than a t4g.medium. To go back to one, run `make deploy-down`, take the line out and run
`make deploy-up`.

Two copies on one VM share the load and survive a crash of one of them, not the loss of the VM.
For that, run the same image on a second VM, put a load balancer that asks `/readyz` in front, and
move Postgres and Redis to replicated services. All three cost money every month.

## Team access and audit log

Without this, alerts still start runs, but nobody can start one with `POST /v1/runs`
([ADR-0050](adr/0050-closed-by-default-and-request-limits.md)).

Give each person their own key instead of sharing the approval token
([ADR-0048](adr/0048-team-access-roles-and-audit-log.md)). On the VM, in the repo folder:

```bash
make access-key NAME=parth ROLE=admin TEAM=platform
```

It prints the key once (hand it over privately) and a line to put in `access.json`:

```json
{"members": [{"name": "parth", "role": "admin", "team": "platform", "key_sha256": "..."}]}
```

Set `INCIDENTPILOT_ACCESS_FILE=/repo/access.json` in `.env` and `make deploy-up` again. Roles:
viewer, responder (start runs), approver (decide fixes), admin (read `GET /v1/audit`). To remove
someone, delete their line and restart the API. `access.json` is git-ignored.

The database refuses to change or delete an event, and each event carries a seal that depends on all
the events before it ([ADR-0067](adr/0067-an-audit-log-that-shows-tampering.md)). To check them all:

```bash
make deploy-audit
```

It prints how many events there are and the newest seal. Keep that line somewhere else now and then: a
later check must still hold that number and that seal.

## Request limits

Each caller may send 600 reads and 60 writes a minute, and gets 429 after that. Change the numbers
with `INCIDENTPILOT_RATE_LIMIT_READS`, `INCIDENTPILOT_RATE_LIMIT_WRITES` and
`INCIDENTPILOT_RATE_LIMIT_WEBHOOK`; 0 turns one off.

When 100 runs already wait for a worker, a new one gets 503 and Alertmanager sends its alert again
later. Change that with `INCIDENTPILOT_MOST_WAITING_RUNS`
([ADR-0065](adr/0065-refuse-early-and-keep-failed-runs.md)).

Runs for critical alerts are started before the others.

## Old runs

Every run is kept until you say otherwise. To delete the ones that finished more than 90 days ago, set
`INCIDENTPILOT_KEEP_RUNS_DAYS=90` in `.env` and `make deploy-up` again
([ADR-0069](adr/0069-urgent-runs-first-and-a-daily-clean-up.md)). The workers then look once a day. Runs
in someone's history stay, and so do the lessons for later investigations. Links to a deleted run stop
working, and only the daily [backups](#backups) can bring it back.

## Failed runs

A run fails when its worker had three errors with it, or when three workers stopped while running it.
It is kept, and with Slack or PagerDuty set up you hear about it.

```bash
make deploy-failed               # the newest 20, with the reason
make deploy-failed RUN=<id>      # investigate that alert again, as a new run
```

## Switch a feature off for a while

Feature flags change the running server within 10 seconds, with no restart
([ADR-0060](adr/0060-feature-flags-in-postgres.md)):

```bash
make deploy-flags                           # list them
make deploy-flags NAME=sign_up TO=off       # on, off or default
```

| Flag | Off means |
| --- | --- |
| `demo` | the front page says the live demo is offline; one in progress finishes |
| `own_key` | visitors cannot use their own Groq key |
| `sign_up` | no new accounts; people who have one still sign in |
| `two_factor` (off by default) | nobody new can turn on two-factor sign-in; accounts that have it keep it |

Give it the same `PUBLIC=1` and `FIXES=1` as `make deploy-up`. Every change is in the audit log.

## Two-factor sign-in (optional)

People can protect their account with a code from an authenticator app
([ADR-0061](adr/0061-two-factor-with-an-authenticator-app.md)). It is part of every Cognito plan at no
extra price; codes by text message or email are not, so leave those off. Once:

1. In the Cognito console open the user pool, then **Sign-in**, then edit **Multi-factor
   authentication**. Pick **Optional MFA** and, as the only method, **Authenticator apps**.
2. On the VM run `make deploy-flags NAME=two_factor TO=on`.
3. On the site open **History** and turn it on for your own account, then sign out and in again.

If someone loses the phone and the key, make sure that it is really them, then turn it off for them:

```bash
aws cognito-idp admin-set-user-mfa-preference --user-pool-id POOL --username EMAIL \
  --software-token-mfa-settings Enabled=false,PreferredMfa=false
```

## Error tracking (optional)

Errors of the API, the worker and visitors' browsers can go to [Sentry](https://sentry.io), which groups
them and emails you about a new one ([ADR-0062](adr/0062-error-tracking-with-sentry.md)). The free
Developer plan had 5,000 errors a month, one user and 30 days of history in December 2026. It has no way
to pay for more: past the limit, reports stop until the next month.

1. Open an account and pick the **Developer** plan. Make two projects, one for Python and one for
   browser JavaScript.
2. In each, under **Settings > Security & Privacy**, turn on **Prevent Storing of IP Addresses**.
3. Put the Python project's DSN in `.env` as `INCIDENTPILOT_SENTRY_DSN` and `make deploy-up` again.
4. In Vercel, set `NEXT_PUBLIC_SENTRY_DSN` to the other project's DSN and deploy the site again.

Reports hold no requests, variables or people. To turn it off, delete both values.

## Slack and PagerDuty (optional)

Each finished run can be announced ([ADR-0047](adr/0047-slack-and-pagerduty-notifications.md)).
In `.env`, set either or both, then `make deploy-up` again:

- `INCIDENTPILOT_SLACK_WEBHOOK_URL`: in Slack, create an app with an incoming webhook for the
  channel, and paste its `https://hooks.slack.com/services/...` address.
- `INCIDENTPILOT_PAGERDUTY_ROUTING_KEY`: in PagerDuty, add an "Events API v2" integration to a
  service and paste its integration key. Only critical alerts page by default
  (`INCIDENTPILOT_PAGERDUTY_MIN_SEVERITY`).
- `INCIDENTPILOT_PUBLIC_URL`: the address you open the app at, so notices link to the run.

Both are free on their free plans. Notices carry the cause and the plain summary, never log
lines.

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

## Automatic EC2 deployments

[Deploy EC2](../.github/workflows/deploy-ec2.yml) runs after **CI** succeeds on a push
to `main`. It skips pull requests, stale commits, and repositories without
`EC2_DEPLOY_ROLE_ARN`. Vercel continues to deploy `web/` independently. These steps
are for an existing, working VM deployment. Keep SSH restricted to your own IP.

### One-time setup

1. Verify the VM checkout is on `main`, `git status --porcelain` is empty, and the
   deployment user can run Docker and fetch `origin` without a prompt. Keep the existing
   ignored `.env` on the VM. Protect `main` and require review for changes to deployment
   code. The deployment user has Docker access.
2. In EC2, attach an instance profile with `AmazonSSMManagedInstanceCore` or equivalent
   permissions. Ensure SSM Agent is running and the instance appears **Online** in Systems
   Manager Fleet Manager. The agent needs outbound HTTPS to the regional Systems Manager
   endpoints. Keep IMDSv2 required and the hop limit at 1.
3. In IAM → Identity providers, add the OpenID Connect provider
   `https://token.actions.githubusercontent.com` with audience `sts.amazonaws.com` if it
   does not exist. The template defaults to this repository's [immutable GitHub subject](https://docs.github.com/en/actions/reference/security/oidc).
   For a fork, supply its own `GitHubRepository` value in the form
   `OWNER@OWNER_ID/REPO@REPO_ID` or `OWNER/REPO` for legacy subjects.
4. From the repository root on an administrator's workstation, deploy the
   [CloudFormation template](../deploy/ec2.yml) in the instance's region. Set
   `AWS_REGION` and `EC2_INSTANCE_ID` first. Adjust the checkout and overlays to match
   the current deployment. Use `Public=0` for a private stack. Use `Fixes=1` only on a VM
   already configured for [fix proposals](#fix-proposals-optional).

   ```bash
   aws cloudformation deploy --region "$AWS_REGION" --stack-name incidentpilot-deploy \
     --template-file deploy/ec2.yml --capabilities CAPABILITY_IAM \
     --parameter-overrides InstanceId="$EC2_INSTANCE_ID" DeployUser=ubuntu \
       Checkout=/home/ubuntu/incidentpilot Public=1 Fixes=0

   aws cloudformation describe-stacks --region "$AWS_REGION" --stack-name incidentpilot-deploy \
     --query 'Stacks[0].Outputs[?OutputKey==`DeployRoleArn`].OutputValue' --output text
   ```

5. In GitHub → Settings → Secrets and variables → Actions → **Variables**, add repository
   variables `AWS_REGION`, `EC2_INSTANCE_ID`, and finally `EC2_DEPLOY_ROLE_ARN` with the
   printed role ARN. The runner obtains temporary credentials via OIDC. Keep SSH keys,
   AWS access keys and application credentials out of GitHub.

### Verify and recover

On the next merge, watch **Actions → CI** then **Deploy EC2**. To deploy an already
merged revision after setup, re-run **all jobs** of the latest `main` **push** CI run.
The workflow prints the SSM command ID. Use Systems Manager → Run Command → Command
history to see remote output. Reapply CloudFormation when the template or VM settings
change. Remove `EC2_DEPLOY_ROLE_ARN` to pause future deployments.

The VM checks the current remote tip under a lock and fast-forwards to the tested SHA.
A failed `make deploy-up` or `make deploy-smoke` triggers an attempt to restore the prior
checkout, rebuild, and test it. The job remains failed even after successful recovery.
The old release's database is backed up before anything is changed, and without that backup the
deployment stops. Database migrations and volumes are left intact, so keep
migrations compatible with the previous application release. If a job times out or is
cancelled, check the SSM command and VM state before retrying. A remote command may
continue after GitHub stops waiting.

A successful deployment ends with `make deploy-clean`. A cleanup error is logged but does
not fail the job.

## Update, stop, back up

```bash
git pull && make deploy-up        # rebuilds what changed (add PUBLIC=1 if you use it)
make deploy-clean                 # frees disk: untagged images, build cache above 1 GB
make deploy-down                  # stops everything; the data volumes stay
```

Run `make deploy-clean` after a manual update. It removes untagged images from the whole
machine and never touches volumes. Each container keeps at most 30 MB of logs. Do not use
`docker system prune --volumes` or `docker compose down -v`: they can delete the database.

### Backups

The `backup` container saves Postgres once a day ([ADR-0055](adr/0055-daily-tested-backups.md)). Each
backup is restored into a scratch database first, and only one that restores is kept. The newest 14
stay in `../incidentpilot-backups`, beside the checkout. `docker ps` shows the container as
`unhealthy` when the newest backup is more than 26 hours old.

```bash
make deploy-backup                # one more, now (the automatic deploy does this first)
make deploy-backups               # list them, newest first
make deploy-restore FILE=incidentpilot-20261226T020000Z.dump
```

Give `deploy-restore` the same `PUBLIC=1`, `FIXES=1` and `WORKERS=n` as `deploy-up`. It stops the API
and the workers, puts the backup in place and starts them again; the API then migrates an older
backup to its own schema. The database it replaced stays in Postgres as
`incidentpilot_before_<time>`. Drop that one when everything looks right:

```bash
docker compose -f compose.yaml -f compose.deploy.yaml exec postgres \
  psql -U incidentpilot -c 'drop database incidentpilot_before_<time>'
```

Sign-in sessions are left out, so people sign in again after a restore. Redis is not backed up:
it holds the queue and the events of live runs. `BACKUP_EVERY_H`, `BACKUP_KEEP` and `BACKUP_DIR` in
`.env` change the defaults.

These files are on the same disk as the database, so they undo a bad release or a mistake but do
not survive losing the VM. Copy the folder to another machine now and then, for example with
`scp`; it is readable by root only, because it holds people's email addresses.

For a whole-machine backup, take a snapshot of the instance's EBS volume in the EC2 console.
