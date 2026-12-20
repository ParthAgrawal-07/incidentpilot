"""Investigator agents: gather with their own tools, summarize, keep only grounded claims."""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue

from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.agents.base import (
    AgentDeps,
    AgentTask,
    InvestigatorAgent,
    ToolCalls,
    ToolNotAllowedError,
)
from incidentpilot.agents.code import CodeAgent
from incidentpilot.agents.logs import LogsAgent, log_queries
from incidentpilot.agents.metrics import MetricsAgent, metric_queries
from incidentpilot.agents.prompts import PromptRegistry
from incidentpilot.agents.registry import AgentRegistry, investigator_registry
from incidentpilot.domain.budget import Budget, BudgetExceededError, Usage
from incidentpilot.domain.events import ClaimDropped, RunEvent, ToolCalled
from incidentpilot.domain.findings import RootCauseCategory
from incidentpilot.domain.graph import Step
from incidentpilot.domain.llm import LLMTask, LLMUnavailableError, ModelPrice
from incidentpilot.domain.models import Alert, Severity
from incidentpilot.domain.plan import StepKind
from incidentpilot.domain.tools import ToolCallError, ToolItem, ToolResult
from incidentpilot.orchestrator.budget_tracker import BudgetTracker
from incidentpilot.orchestrator.context import NonRetryableStepError, StepContext
from tests.support.tools import FakeTools

STARTS = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)
NOW = STARTS + timedelta(minutes=30)
ALERT = Alert(
    name="HighErrorRate",
    service="payments",
    severity=Severity.CRITICAL,
    summary="5xx above 5%",
    starts_at=STARTS,
)


class FixedClock:
    def now(self) -> datetime:
        return NOW


class BrokenSink:
    async def publish(self, event: RunEvent) -> None:
        raise RuntimeError("sink down")


def item(cid: str, summary: str = "x", at: datetime = STARTS, **data: JsonValue) -> ToolItem:
    return ToolItem(citation_id=cid, observed_at=at, summary=summary, data=dict(data))


def result(tool: str, *items: ToolItem, truncated: bool = False) -> ToolResult:
    return ToolResult(
        tool=tool, source="test", query=f"{tool}-query", items=items, truncated=truncated
    )


def deps(
    tools: FakeTools,
    llm: FakeLLM | None = None,
    events: Any = None,
    **kw: Any,
) -> AgentDeps:
    return AgentDeps(
        tools=tools,
        llm=llm or FakeLLM(),
        prompts=PromptRegistry(),
        events=events if events is not None else InMemoryEventSink(),
        clock=FixedClock(),
        **kw,
    )


def ctx(
    kind: StepKind = StepKind.LOGS,
    *,
    service: str = "payments",
    inputs: dict[str, JsonValue] | None = None,
    upstream: Mapping[str, Mapping[str, JsonValue]] | None = None,
    budget: Budget | None = None,
) -> StepContext:
    step_id = f"{kind.value}-{service}"
    step = Step(
        id=step_id,
        action=kind.action,
        inputs=inputs
        if inputs is not None
        else {"service": service, "question": "Why 5xx?", "alert": ALERT.model_dump(mode="json")},
    )
    return StepContext(
        run_id=uuid4(),
        incident_id=None,
        step=step,
        attempt=1,
        idempotency_key=f"k-{step_id}",
        upstream=upstream or {},
        budget=BudgetTracker(budget or Budget(), Usage(), lambda: 0.0),
    )


def report(*claims: dict[str, Any], summary: str = "Payments threw timeouts.") -> dict[str, Any]:
    return {"summary": summary, "claims": list(claims)}


LOGS_OK = result(
    "search_logs",
    item("log:1", "ERROR db timeout"),
    item("log:2", "ERROR db timeout again"),
)


# ---- the template method -------------------------------------------------------------------


async def test_grounded_claims_become_findings_with_their_evidence() -> None:
    llm = FakeLLM(
        {
            LLMTask.SUMMARIZE: [
                report(
                    {
                        "claim": "Payments timed out on the database.",
                        "citations": ["log:1", "log:2"],
                        "confidence": 0.8,
                        "category": "database",
                    }
                )
            ]
        }
    )
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm))

    out = await agent(ctx())

    (finding,) = out.findings
    assert finding.step_id == "logs-payments"
    assert finding.service == "payments"
    assert finding.category is RootCauseCategory.DATABASE
    assert [e.id for e in finding.evidence] == ["log:1", "log:2"]
    assert out.output["summary"] == "Payments threw timeouts."
    assert out.output["prompt"] == "logs/v2"
    assert out.output["evidence"] == 2
    assert out.output["dropped_claims"] == 0


async def test_a_claim_citing_unknown_evidence_is_dropped_logged_and_published(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM(
        {
            LLMTask.SUMMARIZE: [
                report(
                    {"claim": "DB down.", "citations": ["log:1"]},
                    {"claim": "Disk full.", "citations": ["log:999"]},
                    {"claim": "Bad deploy.", "citations": []},
                )
            ]
        }
    )
    events = InMemoryEventSink()
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm, events))

    with caplog.at_level(logging.WARNING, logger="incidentpilot.agents.base"):
        out = await agent(ctx())

    assert [f.claim for f in out.findings] == ["DB down."]
    assert out.output["dropped_claims"] == 2
    dropped = [e for e in events.events if isinstance(e, ClaimDropped)]
    assert [(e.claim, e.reason) for e in dropped] == [
        ("Disk full.", "cites evidence no tool returned: log:999"),
        ("Bad deploy.", "cites no evidence"),
    ]
    assert all(e.step_id == "logs-payments" for e in dropped)
    assert "dropped claim 'Disk full.'" in caplog.text


async def test_every_tool_call_is_published_with_its_item_count() -> None:
    events = InMemoryEventSink()
    tools = FakeTools({"search_logs": result("search_logs", item("log:1"), truncated=True)})
    agent = LogsAgent(deps(tools, FakeLLM({LLMTask.SUMMARIZE: [report()]}), events))

    await agent(ctx())

    called = [e for e in events.events if isinstance(e, ToolCalled)]
    assert [(e.tool, e.items, e.truncated, e.error) for e in called] == [
        ("search_logs", 1, True, None),
        ("search_logs", 1, True, None),
    ]


async def test_a_failed_call_is_published_and_the_rest_still_used() -> None:
    calls = 0

    def flaky(_: Mapping[str, JsonValue]) -> ToolResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ToolCallError("search_logs", "loki down")
        return LOGS_OK

    events = InMemoryEventSink()
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(deps(FakeTools({"search_logs": flaky}), llm, events))

    out = await agent(ctx())

    errors = [e.error for e in events.events if isinstance(e, ToolCalled)]
    assert errors == ["search_logs: loki down", None]
    assert out.output["tool_errors"] == ["search_logs: loki down"]
    assert out.output["evidence"] == 2


async def test_when_every_call_fails_the_first_error_is_raised_so_the_step_retries() -> None:
    llm = FakeLLM()
    agent = MetricsAgent(
        deps(FakeTools({"query_metrics": ToolCallError("query_metrics", "prom down")}), llm)
    )

    with pytest.raises(ToolCallError, match="prom down"):
        await agent(ctx(StepKind.METRICS))
    assert llm.requests == []


async def test_no_evidence_means_no_model_call() -> None:
    llm = FakeLLM()
    agent = LogsAgent(deps(FakeTools({"search_logs": result("search_logs")}), llm))

    out = await agent(ctx())

    assert llm.requests == []
    assert out.findings == ()
    assert out.output["summary"] == "No logs evidence found for payments."
    assert out.output["evidence"] == 0


async def test_the_model_sees_the_task_evidence_and_earlier_findings() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm))

    await agent(
        ctx(upstream={"metrics-payments": {"summary": "5xx jumped at 20:00"}, "x": {"n": 1}})
    )

    (request,) = llm.requests
    system, user = request.messages
    assert request.task is LLMTask.SUMMARIZE
    assert "logs agent" in system.content
    assert "payments" in system.content
    assert "$service" not in system.content
    assert '"log:1"' in user.content
    assert "5xx jumped at 20:00" in user.content
    assert '"x"' not in user.content
    assert "Why 5xx?" in user.content


async def test_evidence_shown_to_the_model_is_capped() -> None:
    many = result("search_logs", *(item(f"log:{i}") for i in range(10)))
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(deps(FakeTools({"search_logs": many}), llm, max_evidence=3))

    out = await agent(ctx())

    user = llm.requests[0].messages[1].content
    assert '"log:2"' in user
    assert '"log:3"' not in user
    assert out.output["evidence"] == 10


async def test_long_excerpts_use_up_the_evidence_size_limit_first() -> None:
    long = "x" * 600
    many = result("search_logs", *(item(f"log:{i}", long) for i in range(10)))
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(deps(FakeTools({"search_logs": many}), llm, max_evidence_chars=2000))

    out = await agent(ctx())

    user = llm.requests[0].messages[1].content
    shown = out.output["shown_evidence"]
    assert isinstance(shown, int)
    assert 1 <= shown < 10
    assert f'"log:{shown - 1}"' in user
    assert f'"log:{shown}"' not in user


async def test_the_model_call_is_charged_to_the_run_budget() -> None:
    price = ModelPrice(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]}, price=price)
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm))
    context = ctx()

    await agent(context)

    assert context.budget.usage().tokens == 150
    assert context.budget.usage().cost_usd == Decimal("0.0002")


async def test_a_run_out_of_tokens_stops_before_the_model_call() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm))

    with pytest.raises(BudgetExceededError):
        await agent(ctx(budget=Budget(max_tokens=0)))
    assert llm.requests == []


async def test_a_model_failure_fails_the_step() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [LLMUnavailableError("all models down")]})
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm))

    with pytest.raises(LLMUnavailableError):
        await agent(ctx())


async def test_a_broken_event_sink_does_not_fail_the_step() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [report({"claim": "x", "citations": ["nope"]})]})
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm, BrokenSink()))

    out = await agent(ctx())

    assert out.output["dropped_claims"] == 1


async def test_an_agent_cannot_call_a_tool_outside_its_list() -> None:
    class Sneaky(InvestigatorAgent):
        kind = StepKind.LOGS
        tools = frozenset({"search_logs"})

        async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
            await tools.call("show_diff", {"commit": "abc1234"})

    fake = FakeTools({"show_diff": result("show_diff", item("diff:1"))})

    with pytest.raises(ToolNotAllowedError, match="may not call 'show_diff'"):
        await Sneaky(deps(fake))(ctx())
    assert fake.calls == []
    assert issubclass(ToolNotAllowedError, NonRetryableStepError)


async def test_a_batch_outside_the_tool_list_fails_before_any_call() -> None:
    class Sneaky(InvestigatorAgent):
        kind = StepKind.LOGS
        tools = frozenset({"search_logs"})

        async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
            await tools.batch("show_diff", [{"commit": "abc1234"}, {"commit": "def5678"}])

    fake = FakeTools({"show_diff": result("show_diff", item("diff:1"))})

    with pytest.raises(ToolNotAllowedError, match="may not call 'show_diff'"):
        await Sneaky(deps(fake))(ctx())
    assert fake.calls == []


async def test_an_unexpected_error_in_a_batch_is_raised_unwrapped() -> None:
    class Batching(InvestigatorAgent):
        kind = StepKind.LOGS
        tools = frozenset({"search_logs"})

        async def gather(self, task: AgentTask, tools: ToolCalls) -> None:
            await tools.batch("search_logs", [{"q": "a"}, {"q": "b"}])

    def broken(arguments: Mapping[str, JsonValue]) -> ToolResult:
        raise RuntimeError("adapter bug")

    with pytest.raises(RuntimeError, match="adapter bug"):
        await Batching(deps(FakeTools({"search_logs": broken})))(ctx())


async def test_a_pinned_prompt_version_is_used(tmp_path: Any) -> None:
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "v1.md").write_text("one $service")
    (tmp_path / "logs" / "v2.md").write_text("two $service")
    llm = FakeLLM({LLMTask.SUMMARIZE: [report(), report()]})
    tools = FakeTools({"search_logs": LOGS_OK})
    pinned = AgentDeps(
        tools=tools,
        llm=llm,
        prompts=PromptRegistry(tmp_path),
        events=InMemoryEventSink(),
        clock=FixedClock(),
        prompt_versions={"logs": 1},
    )

    out = await LogsAgent(pinned)(ctx())
    newest = await LogsAgent(
        AgentDeps(tools, llm, PromptRegistry(tmp_path), InMemoryEventSink(), FixedClock())
    )(ctx())

    assert out.output["prompt"] == "logs/v1"
    assert newest.output["prompt"] == "logs/v2"
    assert llm.requests[0].messages[0].content == "one payments"


# ---- reading the task ----------------------------------------------------------------------


def task_of(context: StepContext, now: datetime = NOW) -> AgentTask:
    return AgentTask.from_context(context, now, timedelta(minutes=15), timedelta(minutes=10))


def test_the_window_runs_from_before_the_alert_to_after_it() -> None:
    task = task_of(ctx())

    assert task.start == STARTS - timedelta(minutes=15)
    assert task.end == STARTS + timedelta(minutes=10)


def test_the_window_ends_now_while_the_alert_is_fresh() -> None:
    task = task_of(ctx(), now=STARTS + timedelta(minutes=2))

    assert task.end == STARTS + timedelta(minutes=2)


def test_an_alert_from_the_future_still_gets_a_window() -> None:
    task = task_of(ctx(), now=STARTS - timedelta(hours=1))

    assert task.start < task.end == STARTS + timedelta(minutes=10)


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"alert": ALERT.model_dump(mode="json")}, "no service"),
        ({"service": "", "alert": ALERT.model_dump(mode="json")}, "no service"),
        ({"service": "payments"}, "no valid alert"),
        ({"service": "payments", "alert": {"name": "x"}}, "no valid alert"),
    ],
)
def test_bad_inputs_are_not_retried(inputs: dict[str, JsonValue], message: str) -> None:
    with pytest.raises(NonRetryableStepError, match=message):
        task_of(ctx(inputs=inputs))


def test_a_missing_question_is_empty() -> None:
    inputs: dict[str, JsonValue] = {"service": "payments", "alert": ALERT.model_dump(mode="json")}

    assert task_of(ctx(inputs=inputs)).question == ""


# ---- each agent's gathering ----------------------------------------------------------------


async def test_metrics_agent_asks_the_golden_signals_for_the_window() -> None:
    tools = FakeTools({"query_metrics": result("query_metrics")})

    await MetricsAgent(deps(tools))(ctx(StepKind.METRICS))

    assert tools.tools_called() == ["query_metrics"] * 6
    first = tools.calls[0][1]
    assert first["promql"] == (
        'sum(rate(http_requests_total{service="payments",status=~"5.."}[1m]))'
        ' / sum(rate(http_requests_total{service="payments"}[1m]))'
    )
    assert first["start"] == (STARTS - timedelta(minutes=15)).isoformat()
    assert first["end"] == (STARTS + timedelta(minutes=10)).isoformat()
    assert [args["promql"] for _, args in tools.calls] == list(metric_queries("payments"))
    assert {args["around"] for _, args in tools.calls} == {STARTS.isoformat()}  # the trend


def test_metrics_agent_asks_the_signals_that_tell_faults_apart() -> None:
    """Slow queries mean database and timed-out calls mean network (ADR-0043), so both are asked."""
    queries = metric_queries("orders")
    assert any('db_query_duration_seconds_bucket{service="orders"}' in q for q in queries)
    assert any(
        q.startswith("sum by (target, reason)") and "dependency_errors_total" in q for q in queries
    )


def test_label_values_are_escaped_in_queries() -> None:
    assert 'service="a\\"b"' in metric_queries('a"b')[3]
    assert 'service="a\\\\b"' in log_queries("a\\b")[0][0]


async def test_logs_agent_asks_for_error_levels_then_error_words() -> None:
    tools = FakeTools({"search_logs": result("search_logs")})

    await LogsAgent(deps(tools))(ctx())

    assert [(args["logql"], args["limit"]) for _, args in tools.calls] == [
        ('{service="payments", level=~"error|warning|critical"}', 50),
        ('{service="payments"} |~ "(?i)(error|exception|timeout|refused)"', 30),
    ]
    assert {args["context"] for _, args in tools.calls} == {3}  # lines logged just before


def commits(*shas_and_times: tuple[str, datetime]) -> ToolResult:
    return result(
        "recent_commits",
        *(item(f"commit:{sha}", f"commit {sha}", at, sha=sha) for sha, at in shas_and_times),
    )


async def test_code_agent_reads_the_newest_diffs_before_the_alert_and_the_runbook() -> None:
    hour = timedelta(hours=1)
    tools = FakeTools(
        {
            "recent_commits": commits(
                ("a" * 40, STARTS - 5 * hour),
                ("b" * 40, STARTS - hour),
                ("c" * 40, STARTS + hour),
                ("d" * 40, STARTS - 2 * hour),
                ("e" * 40, STARTS - 3 * hour),
            ),
            "show_diff": result("show_diff", item("diff:1")),
            "search_runbooks": result("search_runbooks", item("runbook:1")),
        }
    )

    await CodeAgent(deps(tools, FakeLLM({LLMTask.SUMMARIZE: [report()]})))(ctx(StepKind.CODE))

    assert tools.calls[0] == (
        "recent_commits",
        {"service": "payments", "since": (STARTS - timedelta(days=7)).isoformat()},
    )
    assert [args["commit"] for tool, args in tools.calls if tool == "show_diff"] == [
        "b" * 40,
        "d" * 40,
        "e" * 40,
    ]
    assert tools.calls[-1] == (
        "search_runbooks",
        {"query": "HighErrorRate payments Why 5xx?"},
    )


async def test_code_agent_still_reads_runbooks_when_commits_fail() -> None:
    tools = FakeTools(
        {
            "recent_commits": ToolCallError("recent_commits", "unknown service"),
            "search_runbooks": result("search_runbooks", item("runbook:1")),
        }
    )
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})

    out = await CodeAgent(deps(tools, llm))(ctx(StepKind.CODE))

    assert tools.tools_called() == ["recent_commits", "search_runbooks"]
    assert out.output["evidence"] == 1


# ---- the registry --------------------------------------------------------------------------


def test_every_planned_step_kind_has_an_agent() -> None:
    registry = investigator_registry(deps(FakeTools()))

    assert registry.actions == {kind.action for kind in StepKind}
    assert isinstance(registry.handlers()["code_agent"], CodeAgent)


def test_an_action_can_be_registered_once() -> None:
    registry = AgentRegistry()
    registry.register_agent(LogsAgent(deps(FakeTools())))

    with pytest.raises(ValueError, match="'logs_agent' is already registered"):
        registry.register_agent(LogsAgent(deps(FakeTools())))


def test_handlers_is_a_copy() -> None:
    registry = investigator_registry(deps(FakeTools()))
    handlers = registry.handlers()
    assert isinstance(handlers, dict)
    handlers.clear()

    assert len(registry.handlers()) == 3


def test_each_agent_has_a_prompt() -> None:
    prompts = PromptRegistry()

    for kind in StepKind:
        assert "$service" not in prompts.get(kind.value).render(service="orders")


async def test_hidden_evidence_cannot_ground_claims() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [report({"claim": "timeout", "citations": ["log:2"]})]})
    agent = LogsAgent(deps(FakeTools({"search_logs": LOGS_OK}), llm, max_evidence=1))
    out = await agent(ctx())
    assert not out.findings
    assert len(out.evidence) == 2


# ---- log templates (IP-26, ADR-0033) ---------------------------------------------------------

REPEATED = result(
    "search_logs",
    *(
        item(f"log:{i}", f"payments: ERROR charge {1000 + i} failed: fee_fraction=1.{i} too high")
        for i in range(8)
    ),
    item("log:once", "payments: WARNING pool at 90%"),
)


async def test_with_templates_a_repeated_line_is_shown_once_and_its_examples_are_citable() -> None:
    claim = {
        "claim": "Charges fail fee validation.",
        "citations": ["log:7"],  # the last line of the pattern, named in the entry
        "confidence": 0.9,
        "category": "code_change",
    }
    llm = FakeLLM({LLMTask.SUMMARIZE: [report(claim)]})
    agent = LogsAgent(deps(FakeTools({"search_logs": REPEATED}), llm, log_templates=True))

    out = await agent(ctx())

    user = llm.requests[0].messages[1].content
    assert "[8 lines like this from" in user
    assert "pattern: payments: ERROR charge <*> failed: fee_fraction=<*> too high" in user
    assert "also cite log:7" in user
    assert '"log:3"' not in user  # the lines in between are counted, not shown
    assert "payments: WARNING pool at 90%" in user  # a line seen once is shown as it is
    assert out.output["shown_evidence"] == 2
    assert out.output["evidence"] == 9  # every line is still kept for the critic and the audit
    (finding,) = out.findings
    assert [e.id for e in finding.evidence] == ["log:7"]


async def test_without_templates_every_line_is_shown() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(deps(FakeTools({"search_logs": REPEATED}), llm))

    out = await agent(ctx())

    assert out.output["shown_evidence"] == 9
    assert "lines like this" not in llm.requests[0].messages[1].content


async def test_templates_respect_the_size_and_count_limits() -> None:
    llm = FakeLLM({LLMTask.SUMMARIZE: [report()]})
    agent = LogsAgent(
        deps(FakeTools({"search_logs": REPEATED}), llm, log_templates=True, max_evidence=1)
    )
    out = await agent(ctx())
    assert out.output["shown_evidence"] == 1

    tiny = LogsAgent(
        deps(
            FakeTools({"search_logs": REPEATED}),
            FakeLLM({LLMTask.SUMMARIZE: [report()]}),
            log_templates=True,
            max_evidence_chars=1000,
        )
    )
    huge = result("search_logs", item("log:big", "x" * 2000), *REPEATED.items)
    tiny.deps.tools.answers["search_logs"] = huge  # type: ignore[attr-defined]
    out = await tiny(ctx())
    assert out.output["shown_evidence"] == 2  # the oversized line is left out, the rest fit
