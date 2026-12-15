# ADR-0012: Agents reach observability and code through MCP tool servers

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-10 (observability server), IP-11 (repo and runbook server)

## Context
Agents gather evidence only through tools (FR-3), and every claim in a report must cite the
evidence it rests on (FR-5). The tools reach Prometheus, Loki, Alertmanager and the git
history of the demo services. They must cap what they return, because an LLM's context and a
run's token budget are small (ADR-0008), and they must say when they left something out, so an
agent never reads a partial answer as the whole one.

We could call these systems straight from agent code, but then every agent would need its own
HTTP code, its own caps and its own idea of a citation, and nothing outside IncidentPilot could
reuse the tools. The Model Context Protocol (MCP) is the common way for an LLM application to
offer and call tools, with typed arguments and results. The Python SDK 2.x (`mcp`) ships a
server (`MCPServer`) and a client (`Client`) that talk over stdio, Streamable HTTP, or in
process.

## Decision
- **Two MCP servers, standing alone.** `incidentpilot.mcp_servers.observability` offers
  `query_metrics`, `search_logs` and `list_alerts` (IP-10). `incidentpilot.mcp_servers.repo_runbook`
  offers `recent_commits`, `show_diff`, `search_code` and `search_runbooks` (IP-11). Each
  runs as its own process (`python -m ...`), over stdio by default or Streamable HTTP with
  `--http PORT`. An import-linter contract keeps them free of the rest of the package, so they
  can be lifted out and used by any MCP client.
- **One port, one adapter.** The domain's `ToolPort` has `list_tools()` and `call(tool, args)`.
  `McpToolPort` (adapters/mcp) connects to every configured server, routes each call to the
  server that offers the tool, and refuses two servers offering one tool name. Tool errors,
  bad arguments, timeouts and dead servers all become `ToolCallError`, so an agent handles one
  error type.
- **Cited-result envelope.** Every tool returns `{source, query, items, truncated, total}`, and
  every item has `citation_id`, `observed_at` and `summary` plus its own fields. `ToolResult`
  turns items into `Evidence` with `Evidence.id` set to the citation id. IP-13's agents drop
  any claim whose citations were not returned by a tool in the same run.
- **Stable citation ids.** `<kind>:<16 hex chars of SHA-256>` over canonical JSON of what
  identifies the observation: a metric series by its query, labels, range and step; a log line
  by its stream labels, nanosecond timestamp and text; an alert by fingerprint and start time.
  Asking the same question twice gives the same ids, so a replayed run cites the same evidence.
  The repository server's ids are readable instead: `commit:<sha>`,
  `code:<path>@<short sha>#L<a>-L<b>` for a diff hunk, `code:<path>#L<a>-L<b>` for code in the
  working tree, and `runbook:<id>#<section>`.
- **Git without a shell.** The repository server runs `git` as a child process with a fixed
  argument list. A commit must match 7 to 40 hex characters and goes after
  `--end-of-options`; dates are formatted by the server; paths come after `--`. Code search
  reads files directly, stays inside `demo/` and does not follow links out of it.
- **Runbook search behind an interface.** `RunbookSearch.search(query, limit)` is a keyword
  search for now (words weighted by rarity, title, alert and category words counted three
  times). IP-18 replaces it without changing the tool.
- **Caps on every tool, from settings.** At most 20 series of 60 points, 100 log lines of 500
  characters, 50 alerts, and 24 hours per query (`INCIDENTPILOT_OBS_*` environment variables).
  A capped result sets `truncated` and keeps `total`. NaN and infinite samples become `null`.
  `search_logs` asks Loki for one line more than the limit to know whether more exist.
- **Read only.** The tools only query. Nothing an agent asks can change the observed systems.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Hard-coded Python tools called by agents | No protocol, no extra process | Every agent repeats HTTP code and caps; nothing outside can reuse the tools | Duplicated logic, and FR-3 asks for a tool boundary we can test on its own |
| One MCP server for everything | One process | Observability and git need different permissions and lifecycles | Two small servers are easier to secure and to test |
| LangChain or vendor tool wrappers | Ready-made | Pulls in a framework; caps and citations still ours to add | More dependency for no gain |
| Random UUID citation ids | Simple | Ids change on every call, so a replay or a cache cannot match them | Stable ids make reports reproducible |

## Consequences
- Agents depend only on `ToolPort`; tests use an in-process server or a fake port with no
  network. The server tests drive the real MCP client against recorded Prometheus, Loki and
  Alertmanager responses (`tests/fixtures/observability`), and a pinned contract file
  (`tests/contracts/observability_tools.json`) catches any change to a tool's schema.
- Starting servers as child processes costs about a second per run. A long-lived worker keeps
  one connection open for many runs.
- The servers trust the URLs they are given. In production they must run next to the systems
  they read, with network access limited to those systems.
