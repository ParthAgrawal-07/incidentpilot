"""The domain must stay pure: no I/O, no frameworks, nothing from outer layers (IP-6).

import-linter already stops the domain from importing adapters, agents, api and bootstrap.
This test also stops it importing anything that does I/O, by allowing only the modules below.
"""

import ast
import os
from pathlib import Path

import pytest

DOMAIN = Path(__file__).parents[2] / "src" / "incidentpilot" / "domain"
ALLOWED = {
    "__future__",
    "abc",
    "collections",
    "dataclasses",
    "datetime",
    "decimal",
    "enum",
    "functools",
    "heapq",
    "hashlib",
    "hmac",  # constant-time comparison of key hashes (ADR-0048); pure, no I/O
    "json",
    "contextlib",
    "csv",  # reads the lines it is given; the files are somebody else's (ADR-0072)
    "itertools",
    "math",
    "re",
    "typing",
    "uuid",
    "pydantic",
    "incidentpilot",
}
SOURCES = sorted(DOMAIN.rglob("*.py"))

# mutmut rewrites the sources it mutates and adds its own import; the check means nothing there.
pytestmark = pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ, reason="sources are rewritten by mutmut"
)


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] == "incidentpilot":
                assert node.module.startswith("incidentpilot.domain"), node.module
            roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(DOMAIN)))
def test_domain_module_imports_only_pure_modules(path: Path) -> None:
    assert _imported_roots(path) <= ALLOWED


def test_every_domain_module_was_checked() -> None:
    assert len(SOURCES) >= 8
