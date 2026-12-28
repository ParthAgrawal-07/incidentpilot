from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from incidentpilot.__main__ import main
from incidentpilot.adapters.change_request import GitHubChangeRequest, LocalGitChangeRequest
from incidentpilot.adapters.clock import FixedClock
from incidentpilot.adapters.codebase import RepoCodebase
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.fixed_temperature import FixedTemperatureLLM
from incidentpilot.adapters.groq import GroqLLMClient
from incidentpilot.adapters.groq.catalog import GPT_OSS_120B
from incidentpilot.adapters.groq.prompt_guard import GroqPromptGuard
from incidentpilot.adapters.incident_memory import RetrievalIncidentMemory
from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.adapters.postgres import PgVectorIndex
from incidentpilot.adapters.rate_limit import RateLimits
from incidentpilot.adapters.sandbox import DockerSandbox
from incidentpilot.agents.fix import FixAgent
from incidentpilot.bootstrap import (
    api_runtime,
    build_container,
    change_requests,
    incident_memory,
    index_documents,
    injection_classifier,
    investigator_handlers,
    llm_client,
    tool_guard,
    worker_runtime,
)
from incidentpilot.config import Environment, Settings
from incidentpilot.domain.fix import FIX_ACTION
from incidentpilot.domain.guardrails import WITHHELD_PREFIX, InjectionClassifierError
from incidentpilot.domain.tools import ToolItem, ToolResult
from incidentpilot.retrieval import InMemoryIndex
from tests.support.tools import FakeTools

NOW = datetime(2026, 12, 16, tzinfo=UTC)


def test_container_wires_incident_service() -> None:
    container = build_container(Settings(_env_file=None, environment=Environment.CI))
    assert container.settings.environment is Environment.CI
    assert container.incidents is not None


def test_groq_key_never_appears_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_not_a_real_key")
    settings = Settings(_env_file=None)
    assert settings.groq_api_key is not None
    assert "gsk_not_a_real_key" not in repr(settings)
    assert settings.groq_api_key.get_secret_value() == "gsk_not_a_real_key"


async def test_a_worker_needs_a_database_url() -> None:
    with pytest.raises(RuntimeError, match="INCIDENTPILOT_DATABASE_URL is not set"):
        async with worker_runtime({}, Settings(_env_file=None, database_url=None)):
            pass


def test_connection_urls_never_appear_in_repr() -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://app:hunter2@db/incidents"),
        redis_url=SecretStr("redis://:hunter3@cache:6379/0"),
    )
    assert "hunter2" not in repr(settings)
    assert "hunter3" not in repr(settings)
    assert settings.lease_ttl_s == 30.0


async def test_the_llm_client_needs_a_groq_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match=r"^GROQ_API_KEY is not set; add it to your local .env$"):
        async with llm_client(Settings(_env_file=None)):
            pass


async def test_the_llm_client_is_groq_with_the_configured_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_not_a_real_key")
    settings = Settings(
        _env_file=None,
        groq_base_url="https://proxy.example/v1",
        llm_requests_per_minute=30,
        llm_tokens_per_minute=60_000,
    )

    async with llm_client(settings) as client:
        assert isinstance(client, GroqLLMClient)
        assert client.catalog.limits()[GPT_OSS_120B] == RateLimits(30, 60_000)
        assert "proxy.example/v1/chat/completions" in repr(client)
        assert "gsk_not_a_real_key" not in repr(client)


async def test_a_fixed_temperature_wraps_the_llm_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_not_a_real_key")

    async with llm_client(Settings(_env_file=None, llm_temperature=0)) as client:
        assert isinstance(client, FixedTemperatureLLM)
        assert client.temperature == 0


def test_llm_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.groq_base_url == "https://api.groq.com/openai/v1"
    assert settings.llm_timeout_s == 60.0
    assert settings.llm_requests_per_minute is None
    assert settings.llm_tokens_per_minute is None
    assert settings.llm_temperature is None


# ---- fixes (IP-16) -------------------------------------------------------------------------------


def fix_settings(**values: object) -> Settings:
    return Settings(_env_file=None, fix_enabled=True, repo_root=Path("/srv/repo"), **values)  # type: ignore[arg-type]


def test_fixes_are_off_by_default_and_with_them_off_there_is_no_fix_agent() -> None:
    assert Settings(_env_file=None).fix_enabled is False
    handlers = investigator_handlers(FakeTools(), FakeLLM(), InMemoryEventSink(), FixedClock(NOW))
    assert FIX_ACTION not in handlers
    assert handlers["critic"].propose_fix is False  # type: ignore[attr-defined]


def test_with_fixes_on_the_critic_proposes_and_the_fix_agent_uses_the_configured_sandbox() -> None:
    settings = fix_settings(sandbox_image="box:2", docker_socket="/run/d.sock")
    handlers = investigator_handlers(
        FakeTools(), FakeLLM(), InMemoryEventSink(), FixedClock(NOW), settings
    )
    fix = handlers[FIX_ACTION]
    assert isinstance(fix, FixAgent)
    assert handlers["critic"].propose_fix is True  # type: ignore[attr-defined]
    assert isinstance(fix.sandbox, DockerSandbox)
    assert fix.sandbox.image == "box:2"
    assert isinstance(fix.codebase, RepoCodebase)
    assert fix.codebase.root == Path("/srv/repo")


async def test_approved_fixes_go_to_github_only_with_a_token_and_a_repo() -> None:
    async with httpx.AsyncClient() as http:
        assert isinstance(change_requests(fix_settings(), http), LocalGitChangeRequest)
        only_token = fix_settings(github_token=SecretStr("t"))
        assert isinstance(change_requests(only_token, http), LocalGitChangeRequest)
        both = fix_settings(
            github_token=SecretStr("t"), github_repo="o/demo", fix_base_branch="dev"
        )
        made = change_requests(both, http)
        assert isinstance(made, GitHubChangeRequest)
        assert made.repo == "o/demo"
        assert made.base == "dev"


def test_tokens_never_appear_in_repr() -> None:
    settings = fix_settings(
        approval_token=SecretStr("appr-secret"), github_token=SecretStr("gh-secret")
    )
    assert "appr-secret" not in repr(settings)
    assert "gh-secret" not in repr(settings)


@pytest.mark.parametrize("enabled", [False, True])
async def test_the_api_runtime_reviews_fixes_only_when_they_are_on(enabled: bool) -> None:
    settings = Settings(_env_file=None, fix_enabled=enabled)
    async with api_runtime(settings, llm=FakeLLM(), tools=FakeTools()) as service:
        assert (service.fixes is not None) is enabled


# ---- guardrails (IP-17) ----------------------------------------------------------------------


class Scores:
    def __init__(self, score: float | Exception) -> None:
        self.score = score

    async def injection_score(self, text: str) -> float:
        if isinstance(self.score, Exception):
            raise self.score
        return self.score


def one_line(summary: str) -> ToolResult:
    item = ToolItem(citation_id="log:1", observed_at=NOW, summary=summary)
    return ToolResult(tool="search_logs", source="loki", query="q", items=(item,))


async def test_prompt_guard_is_off_by_default() -> None:
    async with injection_classifier(Settings(_env_file=None)) as classifier:
        assert classifier is None


async def test_prompt_guard_needs_a_groq_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    settings = Settings(_env_file=None, prompt_guard_enabled=True)
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        async with injection_classifier(settings):
            pass


async def test_prompt_guard_uses_the_configured_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_not_a_real_key_0123456789")
    settings = Settings(
        _env_file=None,
        prompt_guard_enabled=True,
        prompt_guard_model="meta-llama/llama-prompt-guard-2-22m",
    )
    async with injection_classifier(settings) as classifier:
        assert isinstance(classifier, GroqPromptGuard)
        assert classifier.model == "meta-llama/llama-prompt-guard-2-22m"
        assert "gsk_" not in repr(classifier)


async def test_the_guard_follows_the_settings() -> None:
    settings = Settings(_env_file=None, guard_max_chars=100, prompt_guard_fail_closed=True)
    long, _ = await tool_guard(settings).screen(one_line("z" * 300))
    assert "[cut 200 characters]" in long.items[0].summary
    down = Scores(InjectionClassifierError("HTTP 503"))
    failed, report = await tool_guard(settings, down).screen(one_line("db pool exhausted"))
    assert failed.items[0].summary.startswith(WITHHELD_PREFIX)
    assert report.withheld == 1


def test_agents_show_at_most_60_evidence_items_by_default() -> None:
    assert Settings(_env_file=None).max_evidence == 60


def test_the_evidence_limit_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INCIDENTPILOT_MAX_EVIDENCE", "20")
    assert Settings(_env_file=None).max_evidence == 20


def test_the_evidence_limit_must_be_at_least_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INCIDENTPILOT_MAX_EVIDENCE", "0")
    with pytest.raises(ValueError, match="max_evidence"):
        Settings(_env_file=None)


def test_every_agent_shows_the_configured_number_of_evidence_items() -> None:
    settings = Settings(_env_file=None, max_evidence=20)
    handlers = investigator_handlers(
        FakeTools(), FakeLLM(), InMemoryEventSink(), FixedClock(NOW), settings
    )
    for kind in ("logs_agent", "metrics_agent", "code_agent", "critic"):
        assert handlers[kind].deps.max_evidence == 20, kind  # type: ignore[attr-defined]


def test_every_agent_gets_the_configured_evidence_size_limit() -> None:
    assert Settings(_env_file=None).max_evidence_chars == 24000
    settings = Settings(_env_file=None, max_evidence_chars=16000)
    handlers = investigator_handlers(
        FakeTools(), FakeLLM(), InMemoryEventSink(), FixedClock(NOW), settings
    )
    for kind in ("logs_agent", "metrics_agent", "code_agent", "critic"):
        assert handlers[kind].deps.max_evidence_chars == 16000, kind  # type: ignore[attr-defined]


async def test_every_agent_screens_with_the_classifier_it_is_given() -> None:
    handlers = investigator_handlers(
        FakeTools(), FakeLLM(), InMemoryEventSink(), FixedClock(NOW), None, Scores(0.99)
    )
    for kind in ("logs_agent", "metrics_agent", "code_agent", "critic"):
        guard = handlers[kind].deps.guard  # type: ignore[attr-defined]
        screened, _ = await guard.screen(one_line("a perfectly ordinary looking line"))
        assert screened.items[0].summary.startswith(WITHHELD_PREFIX), kind


# ---------- incident memory and indexing (IP-18) ----------


async def test_incident_memory_follows_the_settings() -> None:
    assert incident_memory(None, Settings(_env_file=None, incident_memory_enabled=False)) is None
    local = incident_memory(None, Settings(_env_file=None))
    assert isinstance(local, RetrievalIncidentMemory)
    assert isinstance(local.retriever.index, InMemoryIndex)
    assert local.min_score == 0.25
    engine = create_async_engine("postgresql+asyncpg://ip@localhost/ip")
    try:
        on_pg = incident_memory(engine, Settings(_env_file=None, incident_memory_min_score=0.5))
        assert isinstance(on_pg, RetrievalIncidentMemory)
        assert isinstance(on_pg.retriever.index, PgVectorIndex)
        assert on_pg.min_score == 0.5
    finally:
        await engine.dispose()


def test_incident_memory_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.incident_memory_enabled
    assert settings.similar_incidents == 3
    assert settings.runbooks_dir == Path("runbooks")


async def test_indexing_needs_a_database_url() -> None:
    with pytest.raises(RuntimeError, match="INCIDENTPILOT_DATABASE_URL is not set"):
        await index_documents(Settings(_env_file=None, database_url=None))


def test_the_index_command_reports_what_it_indexed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake_index() -> tuple[int, int]:
        return 45, 3

    # Real log lines would stay on for every later test, on a stream that pytest has closed.
    logs: list[str] = []
    monkeypatch.setattr("incidentpilot.bootstrap.logs", logs.append)
    monkeypatch.setattr("incidentpilot.bootstrap.index_documents", fake_index)
    assert main(["index"]) == 0
    assert logs == ["index"]
    assert "indexed 45 runbook sections and 3 resolved incidents" in capsys.readouterr().out
