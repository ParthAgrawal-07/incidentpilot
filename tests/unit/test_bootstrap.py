import pytest

from incidentpilot.bootstrap import build_container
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
