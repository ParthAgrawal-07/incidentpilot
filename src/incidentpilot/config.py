"""Settings loaded only from environment variables (and a local, git-ignored .env)."""

from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from incidentpilot.domain.models import Severity


class Environment(StrEnum):
    LOCAL = "local"
    CI = "ci"
    PRODUCTION = "production"


class Optimization(StrEnum):
    """A named v2 optimization (IP-24, ADR-0031). Each v2 story adds one member.

    ``Settings.optimizations`` empty is v1: the system behaves exactly as it did before the
    first optimization. The benchmark's ``core-v2`` system turns every member on.
    """

    PARALLEL_EARLY_EXIT = "parallel_early_exit"
    """Run more steps at once and stop early once the critic confirms a cause (IP-25)."""

    LOG_TEMPLATES = "log_templates"
    """Show the logs agent one entry per mined log pattern, not one per line (IP-26)."""

    CACHE = "cache"
    """Answer repeated tool and model calls from a cache (IP-27)."""


ALL_OPTIMIZATIONS: frozenset[Optimization] = frozenset(Optimization)
"""Every optimization this build knows: what ``make bench-compare`` calls v2."""


class Settings(BaseSettings):
    """Process configuration. Secrets are SecretStr so they never print in logs or reprs."""

    model_config = SettingsConfigDict(
        env_prefix="INCIDENTPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Environment = Environment.LOCAL
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO", description="Least serious log lines to write (INCIDENTPILOT_LOG_LEVEL)."
    )
    log_json: bool | None = Field(
        default=None,
        description="Write logs as one JSON object per line (INCIDENTPILOT_LOG_JSON, ADR-0053)."
        " Unset: JSON in production, plain text elsewhere.",
    )
    sentry_dsn: SecretStr | None = Field(
        default=None,
        description="Where errors are reported (INCIDENTPILOT_SENTRY_DSN, ADR-0062)."
        " Unset: only in the logs.",
    )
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
    worker_alive_file: Path | None = Field(
        default=None,
        description="A file the worker touches while it is alive, for the container's health check"
        " (INCIDENTPILOT_WORKER_ALIVE_FILE).",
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
    llm_temperature: float | None = Field(
        default=None,
        ge=0,
        le=2,
        description="Force this temperature on every LLM call (the benchmark runs at 0).",
    )
    otel_endpoint: str | None = Field(
        default=None,
        description="OTLP/HTTP collector root for traces, e.g. http://localhost:4318 for the "
        "Jaeger in compose.yaml (INCIDENTPILOT_OTEL_ENDPOINT). Unset: no traces are exported.",
    )
    otel_service_name: str = Field(
        default="incidentpilot",
        min_length=1,
        description="service.name on every span; the API and worker add -api or -worker.",
    )
    webhook_secret: SecretStr | None = Field(
        default=None,
        description="Shared secret of the Alertmanager webhook (INCIDENTPILOT_WEBHOOK_SECRET)."
        " The webhook is off while it is unset.",
    )
    catalog_path: Path = Field(
        default=Path("config/services.yaml"), description="Service catalog the planner uses."
    )
    template_alerts: frozenset[str] = Field(
        default=frozenset(),
        description="Alerts using the deterministic investigation graph instead of an LLM plan.",
    )
    plan_max_steps: int = Field(default=8, ge=1, description="Most steps a plan may have.")
    run_max_tokens: int | None = Field(
        default=60_000, ge=0, description="Default token budget of a run."
    )
    run_max_cost_usd: Decimal | None = Field(
        default=Decimal("0.25"), ge=0, description="Default cost budget of a run, in USD."
    )
    run_max_wall_s: float | None = Field(
        default=600.0, ge=0, description="Default wall-time budget of a run, in seconds."
    )
    idempotency_ttl_s: float = Field(
        default=24 * 3600, gt=0, description="How long an Idempotency-Key or alert is remembered."
    )
    event_log_max_events: int = Field(
        default=2000, ge=10, description="Events kept per run for GET /v1/runs/{id}/events."
    )
    event_log_ttl_s: float = Field(
        default=7 * 24 * 3600, gt=0, description="How long a run's events are kept (Redis)."
    )
    worker_concurrency: int = Field(default=4, ge=1, description="Steps run at once per run.")
    fanout_concurrency: int = Field(
        default=6,
        ge=1,
        description="Steps run at once per run with parallel_early_exit on, tuned against"
        " Groq's rate limits (docs/perf/fanout-sweep.md).",
    )
    early_exit_confidence: float = Field(
        default=0.85,
        gt=0,
        le=1,
        description="With parallel_early_exit on, a cause the early critic confirms at this"
        " confidence or above ends the run without the other services' steps (ADR-0032).",
    )
    tool_cache_ttl_s: float = Field(
        default=300.0,
        gt=0,
        description="With cache on, how long a tool result is reused (window-pinned calls only).",
    )
    llm_cache_ttl_s: float = Field(
        default=3600.0, gt=0, description="With cache on, how long a model reply is reused."
    )
    optimizations: Annotated[frozenset[Optimization], NoDecode] = Field(
        default=frozenset(),
        description="v2 optimizations to turn on, comma-separated (INCIDENTPILOT_OPTIMIZATIONS)."
        " Empty, the default, is v1. Names are the members of Optimization (ADR-0031).",
    )
    worker_drain_s: float = Field(
        default=25.0,
        ge=0,
        le=600,
        description="On SIGTERM, how long a worker lets its current run finish before handing"
        " it back to the queue for another worker (INCIDENTPILOT_WORKER_DRAIN_S, ADR-0049)."
        " Keep it below the container's stop grace period.",
    )
    access_file: Path | None = Field(
        default=None,
        description="JSON access list of named keys with roles (INCIDENTPILOT_ACCESS_FILE,"
        " ADR-0048). Set: starting runs and deciding fixes need a member's key, and admins can"
        " read the audit log. Unset: in production nobody can start a run through the API"
        " (ADR-0050); elsewhere anyone who reaches it can.",
    )
    rate_limit_reads: int = Field(
        default=600,
        ge=0,
        description="GET requests to /v1 per caller and minute (INCIDENTPILOT_RATE_LIMIT_READS,"
        " ADR-0050). An open run page can send several a second. 0: no limit.",
    )
    rate_limit_writes: int = Field(
        default=60, ge=0, description="POST requests to /v1 per caller and minute. 0: no limit."
    )
    rate_limit_webhook: int = Field(
        default=300,
        ge=0,
        description="Alertmanager webhook requests per caller and minute. 0: no limit.",
    )
    most_waiting_runs: int = Field(
        default=100,
        ge=0,
        description="Runs that may wait for a worker before new ones are answered with 503"
        " (INCIDENTPILOT_MOST_WAITING_RUNS, ADR-0065). 0: any number.",
    )
    keep_runs_days: int = Field(
        default=0,
        ge=0,
        description="Days after which a finished run that is in nobody's history is deleted for"
        " good (INCIDENTPILOT_KEEP_RUNS_DAYS, ADR-0069). 0, the default: runs are kept.",
    )
    audit_max_events: int = Field(
        default=10_000, ge=100, description="Audit events kept in memory when there is no database."
    )
    slack_webhook_url: SecretStr | None = Field(
        default=None,
        description="Slack incoming webhook that hears about every finished run"
        " (INCIDENTPILOT_SLACK_WEBHOOK_URL, ADR-0047). Unset: no Slack messages.",
    )
    pagerduty_routing_key: SecretStr | None = Field(
        default=None,
        description="PagerDuty Events API v2 integration key (INCIDENTPILOT_PAGERDUTY_ROUTING_KEY,"
        " ADR-0047). Unset: nothing goes to PagerDuty.",
    )
    pagerduty_min_severity: Severity = Field(
        default=Severity.CRITICAL,
        description="Lowest alert severity whose finished run is sent to PagerDuty.",
    )
    public_url: str | None = Field(
        default=None,
        description="The API's address as people reach it, for links in notices"
        " (INCIDENTPILOT_PUBLIC_URL), e.g. https://incidents.example.com.",
    )
    notify_timeout_s: float = Field(default=10.0, gt=0, le=60)
    fix_enabled: bool = Field(
        default=False,
        description="Propose fixes for code-caused incidents and test them in a Docker sandbox"
        " (INCIDENTPILOT_FIX_ENABLED). Needs the sandbox image and a Docker daemon.",
    )
    sandbox_image: str = Field(
        default="incidentpilot-sandbox:latest", description="Image the fix sandbox runs."
    )
    docker_socket: str = Field(
        default="/var/run/docker.sock", description="Docker daemon socket the sandbox uses."
    )
    repo_root: Path = Field(
        default=Path(),
        description="Checkout of the code under investigation (INCIDENTPILOT_REPO_ROOT).",
    )
    fix_base_branch: str = Field(default="main", description="Branch approved fixes start from.")
    approval_token: SecretStr | None = Field(
        default=None,
        description="Bearer token for approving or rejecting fixes (INCIDENTPILOT_APPROVAL_TOKEN)."
        " Approvals are off while it is unset.",
    )
    github_token: SecretStr | None = Field(
        default=None,
        description="Token that may push branches and open PRs on github_repo"
        " (INCIDENTPILOT_GITHUB_TOKEN). Without it, approved fixes stay on a local branch.",
    )
    github_repo: str | None = Field(
        default=None, description="'owner/name' that approved fixes are proposed to."
    )
    guard_max_chars: int = Field(
        default=1500, ge=100, description="Longest tool text a model is shown, in characters."
    )
    max_evidence: int = Field(
        default=60,
        ge=1,
        description="Most evidence items an investigator shows the model in one step. Lower it"
        " to fit a small tokens-per-minute limit: Groq refuses any request larger than that.",
    )
    max_evidence_chars: int = Field(
        default=24000,
        ge=1000,
        description="Most characters of evidence, excerpts included, an investigator shows the"
        " model in one step. About 4 characters make a token.",
    )
    prompt_guard_enabled: bool = Field(
        default=False,
        description="Also screen tool output with Llama Prompt Guard 2 on Groq"
        " (INCIDENTPILOT_PROMPT_GUARD_ENABLED). Needs GROQ_API_KEY.",
    )
    prompt_guard_model: str = Field(
        default="meta-llama/llama-prompt-guard-2-86m", description="Prompt Guard model on Groq."
    )
    prompt_guard_threshold: float = Field(
        default=0.5, gt=0, le=1, description="Scores at or above this are withheld."
    )
    prompt_guard_fail_closed: bool = Field(
        default=False,
        description="Withhold text when Prompt Guard cannot be reached, instead of passing it"
        " on with a note (the pattern checks and quoting still apply either way).",
    )
    runbooks_dir: Path = Field(
        default=Path("runbooks"), description="Runbooks that `incidentpilot index` loads."
    )
    incident_memory_enabled: bool = Field(
        default=True,
        description="Remember resolved runs and show the planner similar past incidents"
        " (IP-18). Postgres with pgvector when INCIDENTPILOT_DATABASE_URL is set, else memory.",
    )
    similar_incidents: int = Field(
        default=3, ge=0, le=10, description="Past incidents shown to the planner per alert."
    )
    incident_memory_min_score: float = Field(
        default=0.25,
        ge=0.0,
        le=1.0,
        description="Least reranker score (0 to 1) for a past incident to be shown.",
    )

    demo_enabled: bool = Field(
        default=False,
        description="Let anyone who can reach the API run the live demo"
        " (INCIDENTPILOT_DEMO_ENABLED, ADR-0036). Alertmanager's alerts then start no runs:"
        " each demo raises its own.",
    )
    demo_daily_limit: int = Field(default=20, ge=0, description="Live demos per UTC day.")
    demo_visitor_limit: int = Field(
        default=3, ge=0, description="Live demos per visitor address and UTC day."
    )
    demo_own_key_limit: int = Field(
        default=10,
        ge=0,
        description="Live demos per visitor address and UTC day on the visitor's own Groq key;"
        " these do not count towards the daily limit.",
    )
    own_incidents_per_day: int = Field(
        default=10,
        ge=0,
        description="Investigations of their own incidents a person may start per UTC day, on"
        " their own Groq key (INCIDENTPILOT_OWN_INCIDENTS_PER_DAY, ADR-0072). The flag"
        " own_incidents switches the whole feature on.",
    )
    free_incidents_per_day: int = Field(
        default=3,
        ge=0,
        description="First investigations that run on GROQ_API_KEY, for everyone together per UTC"
        " day, so that a new person needs no key (INCIDENTPILOT_FREE_INCIDENTS_PER_DAY, ADR-0075)."
        " Each takes about 25,000 tokens; Groq's free tier allows 200,000 a day. 0: none.",
    )
    paid_plans_on_our_key: bool = Field(
        default=False,
        description="Investigations of accounts on a paid plan run on GROQ_API_KEY, so they need no"
        " key of their own (INCIDENTPILOT_PAID_PLANS_ON_OUR_KEY, ADR-0073). Costs about one US"
        " cent each, and needs more than Groq's free tier.",
    )
    cognito_client_id: str | None = Field(
        default=None,
        description="App client of the Cognito user pool for accounts"
        " (INCIDENTPILOT_COGNITO_CLIENT_ID, ADR-0038). Unset: no accounts.",
    )
    cognito_region: str = Field(default="ap-southeast-2", pattern=r"^[a-z0-9-]+$")
    demo_service_url: str = Field(
        default="http://{service}:8000", description="Where the demo services listen."
    )

    @field_validator("public_url")
    @classmethod
    def _check_public_url(cls, value: str | None) -> str | None:
        """Links in Slack and PagerDuty must be plain web addresses, never anything else."""
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("https://", "http://")) or any(c in value for c in "<>| \t"):
            msg = "INCIDENTPILOT_PUBLIC_URL must be an http(s) address like https://incidents.example.com"
            raise ValueError(msg)
        return value

    @field_validator("optimizations", mode="before")
    @classmethod
    def _split_optimizations(cls, value: Any) -> Any:
        """Accept ``a,b`` from the environment as well as a set or list in code."""
        if isinstance(value, str):
            return frozenset(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    def json_logs(self) -> bool:
        if self.log_json is None:
            return self.environment is Environment.PRODUCTION
        return self.log_json

    def optimized(self, optimization: Optimization) -> bool:
        """Whether one v2 optimization is on."""
        return optimization in self.optimizations

    def step_concurrency(self) -> int:
        """Steps a run executes at once: the tuned fan-out in v2, else worker_concurrency."""
        if self.optimized(Optimization.PARALLEL_EARLY_EXIT):
            return self.fanout_concurrency
        return self.worker_concurrency

    def early_exit_threshold(self) -> float | None:
        """The early critic's confidence bar, or None when early exit is off (v1)."""
        if self.optimized(Optimization.PARALLEL_EARLY_EXIT):
            return self.early_exit_confidence
        return None
