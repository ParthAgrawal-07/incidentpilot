"""Port: a model that scores how likely a text is a prompt attack (e.g. Llama Prompt Guard 2)."""

from __future__ import annotations

from typing import Protocol


class InjectionClassifier(Protocol):
    """Score one text. The guardrail chain decides what score is too high (ADR-0018)."""

    async def injection_score(self, text: str) -> float:
        """Probability from 0 to 1 that ``text`` is a prompt injection or jailbreak.

        Raises InjectionClassifierError when the text cannot be scored.
        """
        ...
