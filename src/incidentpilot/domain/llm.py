"""Language-model calls as the domain sees them: requests, replies, token counts and prices.

An agent asks for a *task* (plan, critique, fix, summarize), never for a model by name. The
adapter picks the model, so swapping providers or models is a configuration change. Every
reply is parsed into the Pydantic model the caller asked for, so agents never handle raw text.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MILLION = Decimal(1_000_000)


class LLMTask(StrEnum):
    """What a call is for. Routing picks a model per task."""

    PLAN = "plan"
    CRITIQUE = "critique"
    FIX = "fix"
    SUMMARIZE = "summarize"


class Message(BaseModel):
    """One chat message."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class TokenUsage(BaseModel):
    """Tokens one call (or several calls, added with ``+``) used."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_tokens: int = Field(default=0, ge=0)
    cached_prompt_tokens: int = Field(default=0, ge=0)
    """Part of ``prompt_tokens`` served from the provider's prompt cache (billed lower)."""
    completion_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            cached_prompt_tokens=self.cached_prompt_tokens + other.cached_prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
        )


class ModelPrice(BaseModel):
    """US dollars per million tokens. Cached input defaults to the normal input price."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_per_mtok: Decimal = Field(ge=0)
    output_per_mtok: Decimal = Field(ge=0)
    cached_input_per_mtok: Decimal | None = Field(default=None, ge=0)

    def cost(self, usage: TokenUsage) -> Decimal:
        """Exact cost of the usage; no rounding, so many small calls add up correctly."""
        cached = min(usage.cached_prompt_tokens, usage.prompt_tokens)
        fresh = usage.prompt_tokens - cached
        cached_rate = self.cached_input_per_mtok
        if cached_rate is None:
            cached_rate = self.input_per_mtok
        total = (
            fresh * self.input_per_mtok
            + cached * cached_rate
            + usage.completion_tokens * self.output_per_mtok
        )
        return total / MILLION


class LLMRequest[T: BaseModel](BaseModel):
    """Ask for a reply shaped like ``schema``. The schema's JSON Schema is sent to the model."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    task: LLMTask
    messages: tuple[Message, ...] = Field(min_length=1)
    schema_: type[T] = Field(alias="schema")
    max_tokens: int = Field(default=2048, gt=0)
    temperature: float = Field(default=0.2, ge=0, le=2)
    prompt: str | None = Field(
        default=None, description="Which prompt asked, e.g. ``logs/v1``; recorded on traces."
    )


class Attempt(BaseModel):
    """One call to one model, successful or not. Failed attempts may still have used tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    outcome: Literal["ok", "rate_limited", "unavailable", "bad_output", "rejected"]
    usage: TokenUsage = TokenUsage()
    cost_usd: Decimal = Field(default=Decimal(0), ge=0)


class LLMResponse[T: BaseModel](BaseModel):
    """The parsed reply plus everything spent getting it (all attempts, all models)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: T
    model: str
    """Model that produced ``value``."""
    attempts: tuple[Attempt, ...] = Field(min_length=1)

    @property
    def usage(self) -> TokenUsage:
        return sum((a.usage for a in self.attempts), TokenUsage())

    @property
    def cost_usd(self) -> Decimal:
        return sum((a.cost_usd for a in self.attempts), Decimal(0))

    @property
    def fell_back(self) -> bool:
        """True when the answer came from a model other than the first one tried."""
        return self.model != self.attempts[0].model


class LLMError(Exception):
    """A call failed. ``attempts`` says what was tried and what it cost, for the budget."""

    def __init__(self, message: str, attempts: tuple[Attempt, ...] = ()) -> None:
        super().__init__(message)
        self.attempts = attempts

    @property
    def usage(self) -> TokenUsage:
        return sum((a.usage for a in self.attempts), TokenUsage())

    @property
    def cost_usd(self) -> Decimal:
        return sum((a.cost_usd for a in self.attempts), Decimal(0))


class LLMUnavailableError(LLMError):
    """Every model on the route failed (rate limits, outages, unusable output)."""


class LLMRequestError(LLMError):
    """The provider rejected the request itself (bad key, bad parameters); retrying won't help."""
