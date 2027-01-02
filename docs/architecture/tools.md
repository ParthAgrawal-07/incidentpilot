# Tools for agents (IP-10, IP-11)

Agents read metrics, logs, alerts, commits and runbooks only through the `ToolPort`. Behind it,
`McpToolPort` talks to MCP servers that run as their own processes. Every result item carries a
stable citation id that a finding can point at. See
[ADR-0012](../adr/0012-mcp-tool-servers.md) for the reasoning.

## Components

```mermaid
flowchart LR
    agent[Investigator agents]
    port{{ToolPort}}
    adapter[McpToolPort]
    subgraph obs[observability MCP server]
        qm[query_metrics]
        sl[search_logs]
        la[list_alerts]
    end
    subgraph repo[repo_runbook MCP server]
        rc[recent_commits]
        sd[show_diff]
        sc[search_code]
        sr[search_runbooks]
    end
    prom[(Prometheus)]
    loki[(Loki)]
    am[(Alertmanager)]
    git[(git history of demo/)]
    rb[(runbooks/)]

    agent --> port
    port -.implemented by.-> adapter
    adapter -- MCP over stdio or HTTP --> obs
    adapter -- MCP over stdio or HTTP --> repo
    qm --> prom
    sl --> loki
    la --> am
    rc --> git
    sd --> git
    sc --> git
    sr --> rb
```

## Somebody's own incident

`MaterialTools` is a second implementation of the port, for runs whose logs and metrics a person gave
([ADR-0072](../adr/0072-investigate-your-own-incident.md)). It knows that one incident and nothing else:
it starts no process and calls no address.

```mermaid
sequenceDiagram
    participant P as Person
    participant A as API (OwnIncidents)
    participant R as Redis, encrypted
    participant W as Worker (OwnKeyHandlers)
    participant M as MaterialTools
    P->>A: POST /v1/account/incidents (logs, metrics, changes, key)
    A->>A: signed in, flag on, none running, under the daily limit, Groq takes the key
    A->>R: key and material, for an hour at most
    A->>A: in the person's history, then saved and queued as a private run
    A-->>P: 202, run id
    W->>R: key and material of this run
    W->>M: search_logs, query_metrics, recent_commits
    M-->>W: cited lines, series and changes, which pass the guardrails
    W->>R: delete both when the run has ended
```

## Classes

```mermaid
classDiagram
    direction LR

    class ToolPort {
        <<Protocol>>
        +list_tools() tuple~ToolSpec~
        +call(tool, arguments) ToolResult
    }
    class ToolSpec {
        +str name
        +str description
        +dict input_schema
    }
    class ToolResult {
        +str tool
        +str source
        +str query
        +tuple~ToolItem~ items
        +bool truncated
        +citation_ids() frozenset~str~
        +evidence() tuple~Evidence~
    }
    class ToolItem {
        +str citation_id
        +datetime observed_at
        +str summary
        +dict data
    }
    class Evidence {
        +str id
        +str source
        +str query
        +str summary
        +datetime observed_at
    }
    class McpToolPort {
        +connect(targets, timeout_s) McpToolPort
    }
    class ToolCallError
    class UnknownToolError

    ToolPort <|.. McpToolPort
    ToolResult *-- ToolItem
    ToolResult ..> Evidence : makes
    ToolPort ..> ToolCallError : raises
    ToolCallError <|-- UnknownToolError
```

## A tool call

```mermaid
sequenceDiagram
    participant A as Agent
    participant P as McpToolPort
    participant S as observability server
    participant L as Loki

    A->>P: call("search_logs", {logql, start, end, limit})
    P->>S: tools/call over MCP
    S->>S: check range (tz-aware, end after start, at most 24 h)
    S->>L: query_range(limit + 1, backward)
    L-->>S: streams
    S->>S: newest first, cap lines, clip text, citation ids
    S-->>P: {source, query, items, truncated, total}
    P-->>A: ToolResult
    A->>A: result.evidence() gives Evidence with ids to cite
```

## Results and limits

| Tool | Item | Citation id from | Cap (default) |
| --- | --- | --- | --- |
| `query_metrics(promql, start, end, step_s=15, around=None)` | one series: labels, points, last, min, max, mean; with `around`, a `text` trend: value before it, at it and the peak after it | query, labels, range, step | 20 series, 60 points each, step at least 1 s |
| `search_logs(logql, start, end, limit=50, context=0)` | one line: labels, text, level; with `context`, a `text` excerpt: the lines its service logged just before it | stream labels, nanosecond time, text | 100 lines, 500 characters each; context for the newest 5 matches, at most 5 lines from the 60 s before each |
| `list_alerts()` | one firing alert: name, service, severity, labels, annotations | fingerprint, start time | 50 alerts |

| `recent_commits(service, since)` | one commit: sha, author, subject, changed files | `commit:<full sha>` | 20 commits, `since` at most 90 days back |
| `show_diff(commit)` | one diff hunk inside `demo/`: path, change, line ranges, text | `code:<path>@<short sha>#L<a>-L<b>` | 30 hunks of 80 lines |
| `search_code(query, path_glob="*.py")` | lines around a literal match in the working tree | `code:<path>#L<a>-L<b>` | 40 matches, 2 lines of context |
| `search_runbooks(query)` | one runbook section, best first | `runbook:<id>#<section>` | 5 sections of 1,500 characters |

The observability ids are hashes of what identifies the observation; the repository ids are
readable, because a sha, a path with lines and a runbook section already identify themselves.

`recent_commits` reads the service's own file (`demo/services/<service>.py`) and the code all
services share (`demo/common`). Git runs as a child process with a fixed argument list and no
shell: a commit must be 7 to 40 hex characters and is passed after `--end-of-options`, and
paths come after `--`. `search_code` reads files directly, never follows a link out of
`demo/`, and refuses patterns with `..` or an absolute path. Runbook search is keyword
search weighted by how rare each word is (IP-18 replaces it behind the same interface).

Every query range must include a timezone, end after start, and span at most 24 hours. A
backend that is down, slow or refuses the query gives a tool error naming the backend and its
message.
