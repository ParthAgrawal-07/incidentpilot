"""Settings loaded only from environment variables (and a local, git-ignored .env)."""

from enum import StrEnum

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    CI = "ci"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """Process configuration. Secrets are SecretStr so they never print in logs or reprs."""

    model_config = SettingsConfigDict(
        env_prefix="INCIDENTPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Environment = Environment.LOCAL
    log_level: str = "INFO"
    groq_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="GROQ_API_KEY",
        description="Groq API key. Lives only in the local .env, never in git.",
    )
    database_url: SecretStr | None = Field(
        default=None,
        description="Postgres URL for run checkpoints (INCIDENTPILOT_DATABASE_URL).",
    )
    redis_url: SecretStr = Field(
        default=SecretStr("redis://localhost:6379/0"),
        description="Redis URL for the run queue (INCIDENTPILOT_REDIS_URL).",
    )
    lease_ttl_s: float = Field(
        default=30.0, gt=0, description="How long a worker's claim on a run lasts unless renewed."
    )
    groq_base_url: str = Field(
        default="https://api.groq.com/openai/v1",
        description="Groq's OpenAI-compatible API root (INCIDENTPILOT_GROQ_BASE_URL).",
    )
    llm_timeout_s: float = Field(
        default=60.0, gt=0, description="Longest wait for one LLM HTTP call."
    )
    llm_requests_per_minute: int | None = Field(
        default=None,
        gt=0,
        description="Override every model's request limit (a higher Groq tier allows more).",
    )
    llm_tokens_per_minute: int | None = Field(
        default=None, gt=0, description="Override every model's token-per-minute limit."
    )
