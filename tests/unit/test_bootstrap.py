import pytest
from pydantic import SecretStr

from incidentpilot.bootstrap import build_container, worker_runtime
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
