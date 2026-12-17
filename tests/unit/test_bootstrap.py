from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from incidentpilot.adapters.change_request import GitHubChangeRequest, LocalGitChangeRequest
from incidentpilot.adapters.clock import FixedClock
from incidentpilot.adapters.codebase import RepoCodebase
from incidentpilot.adapters.fake_llm import FakeLLM
from incidentpilot.adapters.groq import GroqLLMClient
from incidentpilot.adapters.groq.catalog import GPT_OSS_120B
from incidentpilot.adapters.memory import InMemoryEventSink
from incidentpilot.adapters.rate_limit import RateLimits
from incidentpilot.adapters.sandbox import DockerSandbox
from incidentpilot.agents.fix import FixAgent
from incidentpilot.bootstrap import (
    api_runtime,
    build_container,
    change_requests,
    investigator_handlers,
    llm_client,
    worker_runtime,
)
from incidentpilot.config import Environment, Settings
from incidentpilot.domain.fix import FIX_ACTION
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


def test_llm_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.groq_base_url == "https://api.groq.com/openai/v1"
    assert settings.llm_timeout_s == 60.0
    assert settings.llm_requests_per_minute is None
    assert settings.llm_tokens_per_minute is None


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
