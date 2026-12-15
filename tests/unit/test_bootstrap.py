import pytest
from pydantic import SecretStr

from incidentpilot.adapters.groq import GroqLLMClient
from incidentpilot.adapters.groq.catalog import GPT_OSS_120B
from incidentpilot.adapters.rate_limit import RateLimits
from incidentpilot.bootstrap import build_container, llm_client, worker_runtime
from incidentpilot.config import Environment, Settings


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
