"""Offline runs of the full pipeline for profiling and for measuring prompt size (IP-24).

The planner, the logs, metrics and code agents, the critic, the guardrails and the
``DagScheduler`` all run for real. Only the model and the tools are scripted: the model answers
each task at once (or after ``--latency`` seconds) and cites the evidence it was shown, and the
tools return evidence shaped like the demo stack's: 80 log lines from a handful of templates,
metric series, commits, diffs and runbooks. No network, no key, no Docker.

    uv run python -m tools.profile_run --runs 30          # what `make profile` records
    uv run python -m tools.profile_run --runs 5 --json    # per-run numbers as JSON

``--simulate-groq`` adds a model of Groq's base plan instead of answering at once: each call
takes 2 s (summaries, gpt-oss-20b) or 5 s (plan and critique, gpt-oss-120b), and every model
has 10 requests and 8,000 tokens a minute, enforced by the product's own token buckets. Time
runs 60 times faster than the clock and is reported scaled back, so a sweep takes seconds:

    uv run python -m tools.profile_run --runs 3 --simulate-groq --concurrency 4

Prompt tokens are estimated as characters / 4 (the same rule as ``max_evidence_chars``), so
they compare settings with each other; they are not Groq's own counts. A live run spends most
of its time waiting for Groq, which this script leaves out on purpose: the profile shows the
CPU time the pipeline itself spends (docs/perf/README.md).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, JsonValue

from incidentpilot.adapters.cache import InMemoryCache
from incidentpilot.adapters.catalog import load_service_catalog
from incidentpilot.adapters.events import LoggingEventSink
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.groq.catalog import DEFAULT_CATALOG
from incidentpilot.adapters.memory import InMemoryStateStore
from incidentpilot.adapters.rate_limit import TokenBucket
from incidentpilot.agents.planner import Planner
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.quoting import unquote
from incidentpilot.bootstrap import cached_llm, default_budget, investigator_handlers, run_cache
from incidentpilot.config import Settings
from incidentpilot.domain.llm import LLMRequest, LLMResponse, LLMTask, TokenUsage
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.run import Run
from incidentpilot.domain.tools import ToolCallError, ToolItem, ToolResult, ToolSpec
from incidentpilot.orchestrator.scheduler import DagScheduler

STARTS = datetime(2027, 1, 25, 9, 0, tzinfo=UTC)
ALERT = Alert(
    name="HighErrorRate",
    service="payments",
    severity=Severity.CRITICAL,
    summary="payments 5xx above 5% for 2 minutes",
    starts_at=STARTS,
)
PLAN = {
    "rationale": "Payments fails; orders calls it. Check logs, metrics and recent changes.",
    "steps": [
        {"id": "logs-payments", "kind": "logs", "service": "payments"},
        {"id": "metrics-payments", "kind": "metrics", "service": "payments"},
        {"id": "code-payments", "kind": "code", "service": "payments"},
        {"id": "logs-orders", "kind": "logs", "service": "orders"},
        {"id": "metrics-orders", "kind": "metrics", "service": "orders"},
    ],
}
LOG_TEMPLATES = (
    "ERROR charge {n} failed: fee_fraction={f} must be below 1 (order_id={o})",
    "ERROR POST /charge 500 in {ms}ms request_id={r}",
    "WARNING retrying charge {n} after {ms}ms backoff (attempt {a})",
    "ERROR upstream payments returned 500 for order {o} request_id={r}",
    "WARNING slow query on orders table: {ms}ms rows={n}",
    "ERROR exception in handler: ValueError('fee_fraction must be below 1') trace_id={r}",
)
CHARS_PER_TOKEN = 4
COMPLETION_TOKENS = 150
TIME_SCALE = 60.0
"""Simulated seconds per real second with --simulate-groq."""
SIMULATED_LATENCY_S = {
    LLMTask.PLAN: 5.0,
    LLMTask.CRITIQUE: 5.0,
    LLMTask.FIX: 5.0,
    LLMTask.SUMMARIZE: 2.0,
}


def _log_line(i: int, service: str) -> str:
    template = LOG_TEMPLATES[(i * 7 + len(service)) % len(LOG_TEMPLATES)]
    return template.format(
        n=1000 + i * 13,
        f=f"1.{i % 9}",
        o=f"ord-{48000 + i * 31}",
        ms=120 + (i * 37) % 1900,
        r=f"{(i * 2654435761) % 16**12:012x}",
        a=1 + i % 3,
    )


def _logs(arguments: Mapping[str, JsonValue]) -> ToolResult:
    query = str(arguments.get("logql", ""))
    service = re.search(r'service="([^"]+)"', query)
    name = service.group(1) if service else "payments"
    limit = int(str(arguments.get("limit", 50)))
    offset = 0 if "level" in query else 500
    items = tuple(
        ToolItem(
            citation_id=f"log:{name}:{offset + i:05d}",
            observed_at=STARTS - timedelta(seconds=5 * (limit - i)),
            summary=_log_line(offset + i, name),
            data={"level": "error", "service": name},
        )
        for i in range(limit)
    )
    return ToolResult(tool="search_logs", source="loki", query=query, items=items, truncated=True)


METRIC_SHAPES: dict[tuple[str, str], tuple[tuple[str, float, float], ...]] = {
    # (service, series) -> (labels, before, after): payments fails, orders fails because of it
    ("payments", "errors"): (("{}", 0.0, 0.42),),
    ("orders", "errors"): (("{}", 0.0, 0.31),),
    ("orders", "dependency"): (('{reason="error",target="payments"}', 0.0, 1.6),),
}
"""Series shaped like the demo's during a payments error incident (ADR-0043). Others are flat."""
FLAT = {
    "errors": 0.0,
    "latency": 0.04,
    "db": 0.005,
    "memory": 7.2e7,
    "up": 1.0,
}


def _series(query: str) -> str | None:
    for marker, name in (
        ("dependency_errors_total", "dependency"),
        ("db_query_duration_seconds", "db"),
        ("http_request_duration_seconds", "latency"),
        ("http_requests_total", "errors"),
        ("process_resident_memory_bytes", "memory"),
        ("up{", "up"),
    ):
        if marker in query:
            return name
    return None


def _metrics(arguments: Mapping[str, JsonValue]) -> ToolResult:
    query = str(arguments.get("promql", arguments.get("query", "")))
    found = re.search(r'service="([^"]+)"', query)
    service = found.group(1) if found else "payments"
    series = _series(query) or "up"
    shapes = METRIC_SHAPES.get((service, series))
    if shapes is None:
        flat = FLAT.get(series)
        shapes = () if flat is None else (("{}", flat, flat),)
    items = tuple(
        ToolItem(
            citation_id=f"metric:{abs(hash((query, labels))) % 10**8:08d}",
            observed_at=STARTS,
            summary=f"{labels}: last {after:.4g}, min {min(before, after):.4g}, "
            f"max {max(before, after):.4g}, mean {(before + after) / 2:.4g} over 100 points",
        )
        for labels, before, after in shapes
    )
    return ToolResult(tool="query_metrics", source="prometheus", query=query or "q", items=items)


def _commits(arguments: Mapping[str, JsonValue]) -> ToolResult:
    service = str(arguments.get("service", "payments"))
    items = tuple(
        ToolItem(
            citation_id=f"commit:{service}:{i}",
            observed_at=STARTS - (timedelta(minutes=10) if i == 0 else timedelta(hours=2 + i)),
            summary=f"commit {i}abc: change fee handling in {service} ({i + 1} files)",
            data={"sha": f"{i}abc{service}"},
        )
        for i in range(5)
    )
    since = (STARTS - timedelta(days=7)).isoformat()
    return ToolResult(
        tool="recent_commits",
        source="git",
        query=f"commits to {service} since {since}",
        items=items,
    )


def _diff(arguments: Mapping[str, JsonValue]) -> ToolResult:
    sha = str(arguments.get("commit", "x"))
    item = ToolItem(
        citation_id=f"diff:{sha}",
        observed_at=STARTS - timedelta(hours=2),
        summary=f"{sha}: -    if fee_fraction < 1:\n+    if fee_fraction <= 1.5:",
    )
    return ToolResult(tool="show_diff", source="git", query=sha, items=(item,))


def _runbooks(arguments: Mapping[str, JsonValue]) -> ToolResult:
    query = str(arguments.get("query", "q"))
    items = tuple(
        ToolItem(
            citation_id=f"runbook:{name}",
            observed_at=STARTS,
            summary=f"Runbook {name}: check recent deploys, roll back a bad fee change.",
        )
        for name in ("payments-errors", "bad-deploy", "upstream-timeouts")
    )
    return ToolResult(tool="search_runbooks", source="runbooks", query=query, items=items)


ANSWERS = {
    "search_logs": _logs,
    "query_metrics": _metrics,
    "recent_commits": _commits,
    "show_diff": _diff,
    "search_runbooks": _runbooks,
}


class ScriptedTools:
    """A ToolPort answering from the functions above."""

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        return tuple(ToolSpec(name=name) for name in ANSWERS)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        answer = ANSWERS.get(tool)
        if answer is None:
            raise ToolCallError(tool, "not scripted")
        return answer(arguments)


def _data(request: LLMRequest[Any]) -> Any:
    try:
        return json.loads(unquote(request.messages[-1].content))
    except ValueError:
        return {}


def respond(request: LLMRequest[Any], doubt: bool = False) -> dict[str, Any]:
    """What a cooperative model would answer: cite the first evidence it was shown.

    With ``doubt`` the critic finds claims about services other than the alerting one
    unsupported, as it often does for a symptom, which sends them for a follow-up round.
    """
    if request.task is LLMTask.PLAN:
        return PLAN
    data = _data(request)
    if request.task is LLMTask.CRITIQUE:
        claims = data.get("claims", []) if isinstance(data, dict) else []
        return {
            "verdicts": [
                {
                    "claim_id": c["claim_id"],
                    "role": "cause",
                    "verdict": "unsupported"
                    if doubt and c.get("service") not in (None, ALERT.service)
                    else "supported",
                    "reason": "The cited lines show the failure.",
                    "citations": c.get("evidence", [])[:1],
                }
                for c in claims
            ]
        }
    shown = data.get("evidence", []) if isinstance(data, dict) else []
    ids = [e["id"] for e in shown if isinstance(e, dict) and "id" in e]
    templates = data.get("log_templates", []) if isinstance(data, dict) else []
    ids += [i for t in templates if isinstance(t, dict) for i in t.get("examples", [])]
    service = _service_asked(request)
    claims = [
        {
            "claim": "Charges fail validation: fee_fraction must be below 1."
            if service == ALERT.service
            else f"{service} returns 500 because its calls to payments fail.",
            "citations": ids[:2],
            "confidence": 0.9,
            "category": "code_change" if service == ALERT.service else "application",
            "service": service,
        }
    ]
    return {"summary": "Charges fail fee validation.", "claims": claims if ids else []}


def _service_asked(request: LLMRequest[Any]) -> str:
    """The service an investigator's prompt is about (its system prompt names it)."""
    text = request.messages[0].content if request.messages else ""
    for name in ("orders", "payments", "inventory", "gateway"):
        if f"service {name}" in text:
            return name
    return ALERT.service


class SimulatedGroq:
    """Groq's base-plan limits and typical latency, with time running TIME_SCALE times faster."""

    def __init__(self, limits_scale: float = 1.0) -> None:
        self._buckets: dict[str, tuple[TokenBucket, TokenBucket]] = {}
        for name, spec in DEFAULT_CATALOG.models.items():
            rpm = spec.limits.requests_per_minute * limits_scale
            tpm = spec.limits.tokens_per_minute * limits_scale
            self._buckets[name] = (
                TokenBucket(rpm, rpm / 60 * TIME_SCALE),
                TokenBucket(tpm, tpm / 60 * TIME_SCALE),
            )

    async def wait(self, task: LLMTask, tokens: int) -> None:
        model = DEFAULT_CATALOG.route(task)[0].name
        requests, token_bucket = self._buckets[model]
        await requests.acquire(1)
        await token_bucket.acquire(min(tokens, token_bucket.capacity))
        await asyncio.sleep(SIMULATED_LATENCY_S[task] / TIME_SCALE)


@dataclass
class MeasuredLLM:
    """FakeLLM with token counts estimated from prompt size and an optional delay."""

    latency_s: float = 0.0
    groq: SimulatedGroq | None = None
    doubt: bool = False
    fake: FakeLLM = field(init=False)

    def __post_init__(self) -> None:
        self.fake = FakeLLM(responder=lambda request: respond(request, self.doubt))

    calls: int = 0
    prompt_chars: int = 0

    async def complete[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]:
        chars = sum(len(m.content) for m in request.messages)
        if self.groq is not None:
            await self.groq.wait(request.task, chars // CHARS_PER_TOKEN + COMPLETION_TOKENS)
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        self.calls += 1
        self.prompt_chars += chars
        # set and read with no await in between, so concurrent steps keep their own counts
        self.fake.usage = TokenUsage(
            prompt_tokens=chars // CHARS_PER_TOKEN, completion_tokens=COMPLETION_TOKENS
        )
        return await self.fake.complete(request)


class RunNumbers(BaseModel):
    seconds: float
    llm_calls: int
    steps: int = 0
    prompt_chars: int
    prompt_tokens_est: int
    status: str
    findings: int


async def one_run(
    settings: Settings,
    latency_s: float,
    simulate: bool = False,
    limits_scale: float = 1.0,
    cache: InMemoryCache | None = None,
    doubt: bool = False,
) -> RunNumbers:
    groq = SimulatedGroq(limits_scale) if simulate else None
    llm = MeasuredLLM(latency_s=latency_s, groq=groq, doubt=doubt)
    events = LoggingEventSink()
    clock = _Clock()
    started = time.perf_counter()
    budget = default_budget(settings)
    planner = Planner(
        cached_llm(llm, settings, cache),
        PromptRegistry(),
        max_steps=settings.plan_max_steps,
        early_exit_confidence=settings.early_exit_threshold(),
    )
    plan = await planner.plan(ALERT, load_service_catalog(settings.catalog_path), budget)
    scheduler = DagScheduler(
        investigator_handlers(ScriptedTools(), llm, events, clock, settings, cache=cache),
        InMemoryStateStore(),
        events,
        clock,
        concurrency=settings.step_concurrency(),
    )
    run: Run = await scheduler.execute(plan.start_run(clock.now(), budget))
    elapsed = time.perf_counter() - started
    return RunNumbers(
        seconds=round(elapsed * TIME_SCALE if simulate else elapsed, 4),
        llm_calls=llm.calls,
        prompt_chars=llm.prompt_chars,
        prompt_tokens_est=llm.prompt_chars // CHARS_PER_TOKEN,
        status=run.status.value,
        findings=len(run.findings()),
        steps=len(run.graph.steps),
    )


class _Clock:
    def now(self) -> datetime:
        return STARTS + timedelta(minutes=2)


def summary(runs: Sequence[RunNumbers]) -> dict[str, Any]:
    return {
        "runs": len(runs),
        "median_s": statistics.median(r.seconds for r in runs),
        "llm_calls": statistics.median(r.llm_calls for r in runs),
        "steps": statistics.median(r.steps for r in runs),
        "prompt_tokens_est": statistics.median(r.prompt_tokens_est for r in runs),
        "statuses": sorted({r.status for r in runs}),
        "findings": statistics.median(r.findings for r in runs),
    }


async def _main(args: argparse.Namespace) -> list[RunNumbers]:
    overrides: dict[str, Any] = {"catalog_path": Path(args.catalog)}
    if args.optimizations is not None:
        overrides["optimizations"] = args.optimizations
    if args.concurrency is not None:
        overrides["worker_concurrency"] = args.concurrency
        overrides["fanout_concurrency"] = args.concurrency
    settings = Settings(**overrides)
    cache = run_cache(settings)  # one for every run, so later runs repeat the first (IP-27)
    return [
        await one_run(
            settings,
            args.latency,
            args.simulate_groq,
            args.limits_scale,
            cache if isinstance(cache, InMemoryCache) else None,
            args.doubt,
        )
        for _ in range(args.runs)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--latency", type=float, default=0.0, help="seconds per model call")
    parser.add_argument(
        "--optimizations", help="comma-separated v2 optimizations (default: the environment's)"
    )
    parser.add_argument("--concurrency", type=int, help="steps run at once (both settings)")
    parser.add_argument(
        "--simulate-groq", action="store_true", help="base-plan limits and latency, 60x time"
    )
    parser.add_argument(
        "--limits-scale", type=float, default=1.0, help="multiply the simulated rate limits"
    )
    parser.add_argument(
        "--doubt",
        action="store_true",
        help="the critic finds claims about other services unsupported (sends follow-ups)",
    )
    parser.add_argument("--catalog", default="config/services.yaml")
    parser.add_argument("--json", action="store_true", help="print every run as JSON")
    args = parser.parse_args(argv)
    runs = asyncio.run(_main(args))
    if args.json:
        print(json.dumps([r.model_dump() for r in runs], indent=2))
    print(json.dumps(summary(runs), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
