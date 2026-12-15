"""Live tests call the real Groq API. They skip themselves when no key is configured.

The key comes from GROQ_API_KEY in the environment or the local, git-ignored .env. It is
read through Settings, so it stays a SecretStr and is never printed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from incidentpilot.bootstrap import llm_client
from incidentpilot.config import Settings
from incidentpilot.domain.ports.llm_client import LLMClient


@pytest.fixture(scope="session")
def settings() -> Settings:
    resolved = Settings()
    if resolved.groq_api_key is None or not resolved.groq_api_key.get_secret_value():
        pytest.skip("GROQ_API_KEY is not set; live tests only run with a key")
    return resolved


@pytest.fixture
async def llm(settings: Settings) -> AsyncIterator[LLMClient]:
    async with llm_client(settings) as client:
        yield client
