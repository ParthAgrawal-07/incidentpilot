# ADR-0048: Named access keys with roles, and an audit log

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (team workspaces, RBAC and audit logs, P2)

## Context

Starting a run was open to anyone who could reach the API, and approving a fix needed one
shared approval token. The approver's name was whatever the request said, so the record of who
approved a change to production code could not be trusted, and nothing recorded who started
runs or who was refused. The review asked for team access, roles and an audit log.

## Decision

- **An access list of named keys.** `INCIDENTPILOT_ACCESS_FILE` points to a JSON file the
  operator keeps: each member has a name, a team, one role and the SHA-256 hash of their key.
  Keys are made with `make access-key NAME=... ROLE=...`, printed once and never stored. Keys
  are compared by hash in constant time. A wrong or empty file stops the API instead of leaving
  it open.
- **Four roles that add up.** viewer (read), responder (also start runs), approver (also
  approve or reject a tested fix), admin (also read the audit log).
- **With an access list:** `POST /v1/runs` needs responder; approve and reject need approver,
  and the decision is recorded under the key's name, not a name in the request; the shared
  approval token is refused. A missing or unknown key is a 401, a role that is too low a 403.
  The Alertmanager webhook keeps its own secret. Reading runs stays open, as before
  (ADR-0035): the run pages and the live event stream read without a key.
- **An audit log** (`AuditLog` port; Postgres table `audit_events`, append-only; in memory
  without a database). Every started run (by a member, `anonymous` or `alertmanager`), every
  decision on a fix (also a failed one), every refused request and every read of the log is
  recorded with time, actor, role, team, action, target and outcome. Never a key or a body.
  `GET /v1/audit` (admins) reads it newest first, filtered by actor or action.
- Without an access list nothing changes for callers, and the audit log still records starts
  and decisions (a decision under the shared token is marked as such).

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Roles on the Cognito accounts (ADR-0038) | One sign-in for people | Cognito is only set up for the public demo; tools like CI need keys anyway | Keys work for people and tools on any deploy; Cognito groups can map to roles later |
| Keys in Postgres with an admin API | Keys managed without a restart | A bootstrap problem (who makes the first admin) and more attack surface | A file the operator owns is simple to review; an API can be added on the same port |
| OIDC / SSO in front (oauth2-proxy) | Company sign-in | Infrastructure outside the code, and no roles in the app | Can sit in front later; roles and audit still belong in the app |
| Separate workspaces per team (runs scoped by team) | Teams see only their runs | Every run, report, event stream and page needs a team filter | Teams are recorded on every audit event now; scoping reads is the next step |

## Consequences

- An approval now names a real person, which is what makes a fix's paper trail worth having.
- Keys are bearer secrets: anyone holding one acts as that member until it is removed from the
  file and the API restarted. The `ipk_` prefix makes a leaked key easy to search for.
- If the audit store fails, the request still succeeds (the run or decision is already saved)
  and the failure is logged loudly. A stricter deploy could refuse instead.
- Runs started from the public demo are limited by the demo's own rules and not audited here.
- Reads are not scoped by team yet; put the API behind the VPN or gateway if runs are private.
