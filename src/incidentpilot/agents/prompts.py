"""Versioned prompt files, loaded by name.

Prompts live in ``src/incidentpilot/prompts/<name>/v<N>.md`` and ship with the package. A new
wording is a new file (v2, v3...), never an edit to an old one, so every run can record exactly
which prompt it used (``planner/v1``) and results stay comparable across versions.
Placeholders use ``$name``; write ``$$`` for a literal dollar sign.
"""

from __future__ import annotations

import re
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from string import Template

from pydantic import BaseModel, ConfigDict

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_FILE = re.compile(r"^v([1-9][0-9]*)\.md$")


class PromptNotFoundError(LookupError):
    """No prompt file matches the name (and version) asked for."""


class PromptRenderError(KeyError):
    """A placeholder in the prompt has no value."""

    def __str__(self) -> str:
        return str(self.args[0])


class Prompt(BaseModel):
    """One version of one prompt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: int
    text: str

    @property
    def ref(self) -> str:
        """How runs record which prompt they used, e.g. ``planner/v1``."""
        return f"{self.name}/v{self.version}"

    def render(self, **values: str) -> str:
        """The text with every ``$placeholder`` filled in; raise if one is missing."""
        try:
            return Template(self.text).substitute(values)
        except KeyError as exc:
            msg = f"{self.ref} needs a value for {exc.args[0]!r}"
            raise PromptRenderError(msg) from None


class PromptRegistry:
    """Finds prompts by name. Defaults to the prompts packaged with IncidentPilot."""

    def __init__(self, root: Traversable | Path | None = None) -> None:
        self._root: Traversable | Path = (
            root if root is not None else files("incidentpilot") / "prompts"
        )
        self._cache: dict[tuple[str, int], Prompt] = {}

    def _folder(self, name: str) -> Traversable | Path | None:
        if not _NAME.fullmatch(name):
            return None
        folder = self._root / name
        return folder if folder.is_dir() else None

    def versions(self, name: str) -> tuple[int, ...]:
        """Every version of the prompt, oldest first; empty if there is no such prompt."""
        folder = self._folder(name)
        return () if folder is None else _versions_in(folder)

    def get(self, name: str, version: int | None = None) -> Prompt:
        """The given version of the prompt, or its latest version."""
        folder = self._folder(name)
        available = () if folder is None else _versions_in(folder)
        if folder is None or not available:
            msg = f"no prompt named {name!r}"
            raise PromptNotFoundError(msg)
        chosen = available[-1] if version is None else version
        if chosen not in available:
            msg = f"no version {chosen} of prompt {name!r}"
            raise PromptNotFoundError(msg)
        key = (name, chosen)
        if key not in self._cache:
            text = (folder / f"v{chosen}.md").read_text(encoding="utf-8")
            self._cache[key] = Prompt(name=name, version=chosen, text=text)
        return self._cache[key]


def _versions_in(folder: Traversable | Path) -> tuple[int, ...]:
    found = [_FILE.fullmatch(entry.name) for entry in folder.iterdir() if entry.is_file()]
    return tuple(sorted(int(match.group(1)) for match in found if match))
