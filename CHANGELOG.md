# Changelog

All notable changes, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [1.0.0] - unreleased

The first complete release: six one-week sprints, 34 architecture decisions.

### Added
- **Investigate your own incident** (ADR-0072): a signed-in person gives the logs, metrics and changes of
  an incident, and gets a private report. It runs on their own Groq key. What they gave is encrypted
  while the investigation runs and deleted when it ends. Off until the flag `own_incidents` is on.
- **A page for it** at `/investigate`, with an example incident to try. The menu, the front page and the
  history offer it once the flag is on.

- **Plans** (ADR-0073): free, pro and team, each with a number of investigations a month. `make
  deploy-plan EMAIL=... TO=pro` changes one. Paid plans can run on the server's Groq key, which is off.
  Nothing takes money.
- **A free first investigation** (ADR-0075): a new person adds a log file and needs no Groq key. At most
  3 a day for everyone together (`INCIDENTPILOT_FREE_INCIDENTS_PER_DAY`).
- **Privacy, terms and contact pages** (ADR-0074), hidden until the site is told who runs it and when the
  texts were approved. The site's own address is a setting too.

### Security
- **Private investigations** (ADR-0071): a run can be marked so that only the account that started it can
  read its page, report and events. Others get the answer for a run that does not exist. It stays out of
  the incident memory and of Slack and PagerDuty. Nothing starts one yet.
- **Signed-in devices** (ADR-0068): the account page lists where someone is signed in, by browser and
  system, and can sign out one device or all the others.
- **An audit log that shows tampering** (ADR-0067): the database refuses to change or delete an event,
  each event is sealed with the one before it, and `make deploy-audit` checks them all.
- **A closed network for the databases** (ADR-0066): on the VM, Postgres, Redis and the backups cannot
  reach the internet, and the demo shop and the monitoring cannot reach them. The public proxy ends
  connections that send their headers slowly to keep it busy.
- **Known vulnerabilities**: every locked package is looked up in public lists each week and when a
  pull request changes the packages. Weekly update requests now also cover Docker images.
- **Two-factor sign-in** (ADR-0061): an account can ask for a code from an authenticator app as well
  as the password. It is offered once the Cognito pool allows it and the flag `two_factor` is on.
- **Row level security** (ADR-0059): the account tables open only to the person asking. Each account
  query runs as a role that sees one person's rows, so a query that forgets its filter finds nothing
  of anyone else's.
- **Closed by default, with request limits** (ADR-0050): in production `POST /v1/runs` needs an
  access list, and every `/v1` caller has a limit per minute (600 reads, 60 writes), shared by
  all API processes, answered with 429 and `Retry-After`.

### Fixed
- **The site recovers by itself** (ADR-0064): "Try again" really asks the server again, a broken part of
  a report no longer takes the page with it, and pages ask a server that is down less and less often.
  The history keeps the older pages you loaded while you read a report.
- **A deploy no longer cuts the API off** (ADR-0063): when it stops, live pages are told to come back,
  open requests may finish and a demo in progress puts the shop back. Before, one open live page made
  Docker kill the API after 10 s, and the shop could stay broken and the demo locked for minutes.
- Loki now deletes logs after 7 days; it kept them until the disk was full. A deploy that changes a
  file in `observability/` restarts those containers, so that they read it.
- The worker's container has a health check, so a deploy waits until the worker really works.
- `INCIDENTPILOT_LOG_LEVEL` is no longer ignored.
- The live event stream no longer breaks when a run is quiet for 5 s (ADR-0052).

### Changed
- **Ctrl+K on every page** (ADR-0070): search pages, reports and your investigations, or paste a run id.
- **A tour of a report** (ADR-0070): offered once, and there to start again.
- **Links to one observation**: the page opens at it. The evidence can be narrowed to one source.
- The picked failure and the email address survive a refresh; passwords, codes and keys are never kept.
- Dates, numbers and prices follow the browser's language, and picture buttons show their name.
- The site is tested in a real browser on every pull request (`tests/site`).
- **The history can be filtered and tidied**: show one kind of failure, with an address of its own, and
  remove several investigations together, with Undo.
- **Critical alerts go first** (ADR-0069): when investigations wait, the ones for critical alerts are
  started before the others, and after three of them one of the others gets its turn.
- Two steps that ask the same question at the same moment share one tool or model call (ADR-0069).
- **A daily clean-up** (ADR-0069): ended sessions and step results of deleted runs are cleared away.
  `INCIDENTPILOT_KEEP_RUNS_DAYS` also deletes old runs; it is off by default.
- A Postgres pool now opens at most 10 connections (4 for accounts and incident memory) instead of
  15 and 12, so that several API processes and workers cannot use up the server's 100.
- **Time limits and circuit breakers** (ADR-0052): requests, Postgres and Redis calls end after a
  while instead of hanging, and a Groq model or Cognito that fails five times in a row is skipped
  for 30 s.
- **Runs are planned in the worker** (ADR-0051): `POST /v1/runs` and the alert webhook save and
  queue a run and answer at once; its first step, `plan`, adds the others. The API makes no model
  call. Upgrade the API and the workers together.

### Added
- **A load test of the API**: each week, and when a pull request touches the API, 50 people read runs,
  reports and live pages for a minute (`make test-load-api`). It fails when they wait too long.
- **Failed runs can be seen and started again** (ADR-0065): `make deploy-failed` lists them and
  `make deploy-failed RUN=<id>` starts one again. A run that takes three workers down is given up.
- **Limits when there is too much to do** (ADR-0065): with 100 runs waiting, new ones get a 503 that
  says when to come back, and one API process keeps at most 200 live pages open.
- **Error tracking** (ADR-0062): errors of the API, the worker and the browser go to a Sentry project,
  once its DSN is set. Reports hold no requests, addresses, variables or people. A new alert,
  `ApiErrors`, fires when over 5% of requests fail.
- **Feature flags** (ADR-0060): `make deploy-flags NAME=sign_up TO=off` switches the live demo, demos
  on a visitor's own key or new accounts off and on again within 10 seconds, without a restart. Each
  change is in the audit log.
- **Remove with Undo** (ADR-0058): an investigation can be taken off your history, and a message
  offers Undo right after. Its report stays readable by its link.
- **A light theme, short messages and clearer forms** (ADR-0057): a button in the header switches
  between dark and light and is remembered, signing out or deleting an account says so, a live
  investigation says when it is finished, and every wrong field is marked at once, right where it is.
- **Several API processes** (ADR-0056): `DEPLOY_APIS=2` runs two behind a Caddy load balancer. The
  live demo's progress moved to Redis, so any of them can show it, and processes that start
  together no longer race to migrate the database.
- **A calmer website**: grey placeholders while the history and a live run load, the demo shows its
  first stage the moment you press the button (and takes it back if it did not start), nothing
  jumps when the server's answer arrives, evidence search waits for a pause in the typing, and
  pages fade into each other unless the visitor asked for less motion.
- **Daily backups that are tested** (ADR-0055): the one-VM deploy saves Postgres every day and
  before each automatic deploy, restores each backup into a scratch database before it counts, and
  keeps 14. `make deploy-backup`, `deploy-backups` and `deploy-restore`.
- **Pages, batches and Brotli** (ADR-0054): the run history has "Show older", the audit log can be
  read to its beginning, a history page takes 5 queries instead of 121, and reports are sent
  compressed.
- **JSON logs and p95 latency** (ADR-0053): production logs are JSON with the run and trace id, and
  reach Loki; request durations by route are in `GET /metrics`, with an "IncidentPilot / API"
  dashboard and an `ApiSlow` alert when a route's p95 stays above 1 s.
- **Several workers and API processes** (ADR-0049): a stopped worker lets its run finish for up
  to 25 s and otherwise hands it back for another worker to resume, workers send heartbeats,
  `GET /readyz` checks Postgres and Redis and lists live workers, and rate limits count alike
  across API processes.
- **Team access and audit log** (ADR-0048): named access keys with four roles (viewer,
  responder, approver, admin) for starting runs and deciding fixes, approvals recorded under
  the key's name, and an append-only audit log at `GET /v1/audit` for admins.
- **Slack and PagerDuty** (ADR-0047): a finished run is announced in a Slack channel (incoming
  webhook) and, for critical alerts, as a PagerDuty event with one incident per firing alert.
  Each notice has the cause, how sure, what to do and a link to the run, and never raw evidence.
- **Sandbox checks** (ADR-0046): the fix sandbox inspects the container Docker created and refuses
  to start one that is less isolated than asked, caps test output at 1 MiB, and runs with its own
  IPC and cgroup namespaces, an init process and the highest out-of-memory score.
- **Seen before, in plain words** (ADR-0045): the report says when the same fault in the same
  service has happened before, and opens with what happened, what to do and how sure, in fixed
  plain wording, on the run pages too.
- **Fewer rounds** (ADR-0044): no follow-up investigation once the metrics confirm a verified
  cause (10 to 7 model calls in the offline profile), and the VM deploy runs v2 by default.
- **Telemetry checks the diagnosis** (ADR-0043): the metrics agent also reads database query
  time and failed calls by target and reason; the critic's report tells causes from symptoms
  from the run's own metrics, logs and commits, corrects a claim's category where they clearly
  show another, gives a calibrated confidence with a certainty level, names no cause when the
  evidence is too thin (with the reasons), and proposes a fix only for a certain, commit-backed
  code change. `make bench-offline` scores this on all 79 scenarios in seconds.
- **v2 optimizations** behind `INCIDENTPILOT_OPTIMIZATIONS` (IP-24 to IP-27): `make bench-compare`
  (v1 vs v2 on the 15 nightly scenarios), `make profile` (py-spy flame graph), early exit after an
  early critic with tuned fan-out (`parallel_early_exit`), Drain-style log template mining
  (`log_templates`), and caching of window-pinned tool results and model replies (`cache`) with
  `GET /metrics`.
- **Launch** (IP-28): README with C4 diagrams and results, feature guide, demo script, this
  changelog.
- **Review follow-ups** (IP-29 to IP-37): configurable evidence per step, incremental checkpoints
  in rows, ranking by causal evidence, log context and metric trends as screened evidence,
  harder scenarios and a held-out set, a component ladder in the benchmark, a run page built
  around the responder's decision.
- **Evals and delivery** (IP-19 to IP-23): a 79-scenario benchmark with single-agent and
  alert-only baselines, offline PR checks and nightly live evals, one OpenTelemetry trace per
  run, live run events over SSE with a run page, and a LangGraph comparison.
- **Review, fix and safety** (IP-15 to IP-18): a separate critic and the root-cause report, a
  fix agent with a Docker sandbox and human approval, guardrails against prompt injection,
  hybrid retrieval and incident memory.
- **Tools and agents** (IP-10 to IP-14): Observability and Repo/Runbook MCP servers, a planner
  with versioned prompts, logs, metrics and code agents with grounding, the HTTP API and the
  Alertmanager webhook.
- **Orchestrator** (IP-6 to IP-9): runs, task graphs and budgets; an async DAG scheduler with
  retries and timeouts; checkpoints in Postgres and a leased run queue in Redis; the LLM port
  with a Groq adapter, routing, fallback and rate limits.
- **Foundation and demo system** (IP-1 to IP-5): hexagonal scaffold, tooling and CI; four demo
  services with fault injection; Prometheus, Loki, Grafana and Alertmanager; a fault catalog
  with labelled root causes.

[1.0.0]: https://github.com/ParthAgrawal-07/incidentpilot/releases/tag/v1.0.0
