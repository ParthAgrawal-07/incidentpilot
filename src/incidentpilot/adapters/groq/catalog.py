"""Which Groq model serves which task, what each costs and how fast we may call it.

Prices and limits are from Groq's own model pages and rate-limit docs, read on 2026-12-14:
- openai/gpt-oss-120b: $0.33 input, $0.17 cached input, $0.71 output per million tokens
- openai/gpt-oss-20b: $0.17 input, $0.36 output per million tokens
- both: 10 requests and 8,000 tokens per minute on the base plan; JSON Schema output supported

Groq shut down llama-3.3-70b-versatile and llama-3.1-8b-instant for on-demand keys on
2026-08-16 (they are now enterprise-only, priced through sales), so the default routes use
the two GPT-OSS models as each other's fallback. See ADR-0011. To add another model, give
it a ModelSpec and put it on a route; ``GroqCatalog.with_overrides`` changes prices or
limits without code changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from incidentpilot.adapters.rate_limit import RateLimits
from incidentpilot.domain.llm import LLMTask, ModelPrice

GPT_OSS_120B = "openai/gpt-oss-120b"
GPT_OSS_20B = "openai/gpt-oss-20b"

OutputMode = Literal["json_schema", "json_object"]
Effort = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class ModelSpec:
    """What the adapter needs to know about one model."""

    name: str
    price: ModelPrice
    limits: RateLimits
    max_completion_tokens: int
    output: OutputMode = "json_schema"
    """json_schema sends the schema to the provider; json_object asks for any JSON object and
    puts the schema in the system prompt (for models without schema support)."""
    reasoning: bool = False
    """Accepts ``reasoning_effort`` (GPT-OSS does)."""


@dataclass(frozen=True)
class GroqCatalog:
    """Models, the route (primary first, then fallbacks) per task, and reasoning effort."""

    models: Mapping[str, ModelSpec]
    routes: Mapping[LLMTask, tuple[str, ...]]
    effort: Mapping[LLMTask, Effort] = field(default_factory=dict)

    def __post_init__(self) -> None:
        missing_routes = set(LLMTask) - set(self.routes)
        if missing_routes:
            names = ", ".join(sorted(missing_routes))
            msg = f"no route for task(s): {names}"
            raise ValueError(msg)
        for task, route in self.routes.items():
            if not route:
                msg = f"the route for {task} is empty"
                raise ValueError(msg)
            unknown = [m for m in route if m not in self.models]
            if unknown:
                msg = f"the route for {task} names unknown model(s): {', '.join(unknown)}"
                raise ValueError(msg)

    def route(self, task: LLMTask) -> tuple[ModelSpec, ...]:
        return tuple(self.models[name] for name in self.routes[task])

    def limits(self) -> dict[str, RateLimits]:
        return {name: spec.limits for name, spec in self.models.items()}

    def with_overrides(
        self,
        *,
        requests_per_minute: int | None = None,
        tokens_per_minute: int | None = None,
    ) -> GroqCatalog:
        """The same catalog with every model's limits replaced (for a higher-tier account)."""
        models = {
            name: replace(
                spec,
                limits=RateLimits(
                    requests_per_minute or spec.limits.requests_per_minute,
                    tokens_per_minute or spec.limits.tokens_per_minute,
                ),
            )
            for name, spec in self.models.items()
        }
        return replace(self, models=models)


BASE_PLAN_LIMITS = RateLimits(requests_per_minute=10, tokens_per_minute=8_000)

DEFAULT_CATALOG = GroqCatalog(
    models={
        GPT_OSS_120B: ModelSpec(
            name=GPT_OSS_120B,
            price=ModelPrice(
                input_per_mtok=Decimal("0.33"),
                cached_input_per_mtok=Decimal("0.17"),
                output_per_mtok=Decimal("0.71"),
            ),
            limits=BASE_PLAN_LIMITS,
            max_completion_tokens=65_536,
            reasoning=True,
        ),
        GPT_OSS_20B: ModelSpec(
            name=GPT_OSS_20B,
            price=ModelPrice(input_per_mtok=Decimal("0.17"), output_per_mtok=Decimal("0.36")),
            limits=BASE_PLAN_LIMITS,
            max_completion_tokens=65_536,
            reasoning=True,
        ),
    },
    routes={
        LLMTask.PLAN: (GPT_OSS_120B, GPT_OSS_20B),
        LLMTask.CRITIQUE: (GPT_OSS_120B, GPT_OSS_20B),
        LLMTask.FIX: (GPT_OSS_120B, GPT_OSS_20B),
        LLMTask.SUMMARIZE: (GPT_OSS_20B, GPT_OSS_120B),
    },
    effort={
        LLMTask.PLAN: "medium",
        LLMTask.CRITIQUE: "medium",
        LLMTask.FIX: "medium",
        LLMTask.SUMMARIZE: "low",
    },
)
