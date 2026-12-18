"""RepoCodebase: the demo services' code, read from a git checkout (IP-16).

A workspace is everything the demo services' own tests need, read fresh from disk each time:
the ``demo`` package, the in-process test fixture and the demo tests (not the integration
test, which needs Docker). A fix may edit only the service's own module and the shared
``demo/common`` code; tests, fixtures and everything else are read-only to it.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from incidentpilot.domain.fix import Workspace

_SERVICE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
CONFTEST = 'pytest_plugins = ["tests.support.demo_fixtures"]\n'
"""The sandbox has no project conftest; this loads the demo fixture the tests use."""
PYTEST_INI = "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n"
"""Settings the demo tests need, normally in pyproject.toml (which the sandbox does not get)."""
MAX_FILE_BYTES = 200_000


@dataclass(frozen=True)
class RepoLayout:
    """Where things are in the repository, relative to its root."""

    package_dir: str = "demo"
    services_dir: str = "demo/services"
    shared_dirs: tuple[str, ...] = ("demo/common",)
    test_dir: str = "tests/demo"
    support_files: tuple[str, ...] = (
        "tests/__init__.py",
        "tests/support/__init__.py",
        "tests/support/demo_fixtures.py",
    )
    skip_tests: tuple[str, ...] = ("test_integration.py",)
    test_command: tuple[str, ...] = field(
        default=("python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/demo")
    )


class RepoCodebase:
    """CodebasePort over a checkout at ``root``."""

    def __init__(self, root: Path, layout: RepoLayout | None = None) -> None:
        self.root = root.resolve()
        self.layout = layout or RepoLayout()

    async def workspace(self, service: str) -> Workspace | None:
        return await asyncio.to_thread(self.read_workspace, service)

    def read_workspace(self, service: str) -> Workspace | None:
        if not _SERVICE.match(service):
            return None
        layout = self.layout
        module = f"{layout.services_dir}/{service}.py"
        if not self._file(module).is_file():
            return None
        paths = [*self._python_files(layout.package_dir), *layout.support_files]
        paths += [
            p
            for p in self._python_files(layout.test_dir)
            if p.rsplit("/", 1)[-1] not in layout.skip_tests
        ]
        files = {
            path: self._read(path) for path in sorted(set(paths)) if self._file(path).is_file()
        }
        files["conftest.py"] = CONFTEST
        files["pytest.ini"] = PYTEST_INI
        shared = [p for d in layout.shared_dirs for p in self._python_files(d)]
        shared = [p for p in shared if not p.endswith("/__init__.py")]
        return Workspace(
            service=service,
            files=files,
            editable=(module, *shared),
            shown=(module, *shared),
            test_command=layout.test_command,
        )

    def _file(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            msg = f"{relative!r} is outside the repository"
            raise ValueError(msg)
        return path

    def _python_files(self, directory: str) -> list[str]:
        base = self._file(directory)
        if not base.is_dir():
            return []
        return sorted(
            path.relative_to(self.root).as_posix()
            for path in base.rglob("*.py")
            if "__pycache__" not in path.parts and path.is_file() and not path.is_symlink()
        )

    def _read(self, relative: str) -> str:
        path = self._file(relative)
        if path.stat().st_size > MAX_FILE_BYTES:
            msg = f"{relative} is too big to put in a sandbox"
            raise ValueError(msg)
        return path.read_text(encoding="utf-8")
