# Demo script

What to record for the README's 30-second GIF and the 2-minute video. Needs the stack running
(`make up`), `GROQ_API_KEY` in `.env` and the API (`make api`).

## 30-second GIF (docs/media/demo.gif)

1. Grafana's payments dashboard, healthy (2 s).
2. Inject the fault in a terminal (3 s):
   `curl -X POST localhost:8082/inject-fault -H 'content-type: application/json' -d '{"type":"bad_config","params":{"key":"fee_percent","value":-5}}'`
3. The error rate climbs and the alert fires (5 s, speed up).
4. The run page at http://localhost:8800/ui: steps start, findings arrive, the critic verifies
   (12 s, speed up the waits).
5. The report: the root cause, its cited log line and the ranked candidates (8 s).

Record at 1280x720, then convert, for example with
`ffmpeg -i demo.mp4 -vf "fps=12,scale=960:-1" docs/media/demo.gif`, and keep it under 10 MB.
Replace the comment under the README's first paragraph with `![IncidentPilot demo](docs/media/demo.gif)`.

## 2-minute video

| Time | Show | Say |
| --- | --- | --- |
| 0:00 | The README's first paragraph | The problem: the first half hour of an incident is mechanical. |
| 0:15 | Inject a fault, the alert fires | A real stack: four services, Prometheus, Loki, Alertmanager. |
| 0:30 | The run page, steps running in parallel | The planner's DAG, agents through MCP tools, budgets. |
| 0:55 | A claim the critic rejects | Every claim must cite evidence; a separate critic checks. |
| 1:10 | The report, then the trace in Jaeger | Ranked causes, every sentence cited; one trace per run. |
| 1:30 | `make bench-compare` table | Measured: v1 vs v2 on 15 scenarios. |
| 1:45 | The fix waiting for approval | Tested in a sandbox; only a person can approve it. |
