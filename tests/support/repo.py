"""A small git repository built for the Repo/Runbook MCP server's tests.

Commits have fixed authors and dates so shas, ids and ordering are the same on every run.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from incidentpilot.mcp_servers.repo_runbook import (
    KeywordRunbookSearch,
    RepoLayout,
    RepoLimits,
    build_server,
)

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=1)
LAYOUT = RepoLayout(code_dir="demo", services_dir="demo/services", shared_dirs=("demo/common",))

PAYMENTS_V1 = '''"""Payments."""


def fee_for(amount: float, fee_percent: str) -> float:
    percent = float(fee_percent)
    if not 0 <= percent <= 10:
        msg = f"fee_percent must be between 0 and 10, got {fee_percent}"
        raise ValueError(msg)
    return round(amount * percent / 100, 2)
'''

PAYMENTS_V2 = PAYMENTS_V1.replace("<= 10:", "<= 1:  # a fraction now").replace(
    "percent / 100", "percent"
)

RUNBOOK_CONFIG = """# A bad configuration value

Alerts: HighErrorRate
Category: config

## Symptoms
Logs name the setting, for example fee_percent must be between 0 and 10.

## Fix
Set the value back and restart the service.
"""

RUNBOOK_DOWN = """# A service is down

Alerts: ServiceDown
Category: availability

## Symptoms
Prometheus cannot scrape the service.

## Fix
Start the service again.
"""


@dataclass
class DemoRepo:
    root: Path
    shas: dict[str, str] = field(default_factory=dict)

    def git(self, *args: str, when: datetime = T0) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Dev One",
            "GIT_AUTHOR_EMAIL": "dev@example.test",
            "GIT_COMMITTER_NAME": "Dev One",
            "GIT_COMMITTER_EMAIL": "dev@example.test",
            "GIT_AUTHOR_DATE": when.isoformat(),
            "GIT_COMMITTER_DATE": when.isoformat(),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        return subprocess.run(  # noqa: S603
            ["git", "-C", str(self.root), *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
            env=env,
        ).stdout.strip()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, name: str, message: str, when: datetime) -> str:
        self.git("add", "-A", when=when)
        self.git("commit", "-q", "-m", message, when=when)
        self.shas[name] = self.git("rev-parse", "HEAD", when=when)
        return self.shas[name]


def build_demo_repo(root: Path) -> DemoRepo:
    """Four commits: initial code, a payments change, a shared change, then an orders change
    that also adds inventory.

    The working tree also has a file outside demo/ and runbooks, as a real checkout would.
    """
    repo = DemoRepo(root)
    repo.git("init", "-q", "-b", "main")
    repo.write("demo/services/payments.py", PAYMENTS_V1)
    repo.write("demo/services/orders.py", '"""Orders."""\n\nPRICE = 10\n')
    repo.write("demo/services/__init__.py", "")
    repo.write("demo/common/app.py", '"""Shared."""\n\nTIMEOUT_S = 2\n')
    repo.write("README.md", "# readme\n")
    repo.write("runbooks/bad-config.md", RUNBOOK_CONFIG)
    repo.write("runbooks/service-down.md", RUNBOOK_DOWN)
    repo.write("runbooks/README.md", "# Runbooks\n\nNot a runbook.\n")
    repo.commit("initial", "feat: initial demo", T0)
    repo.write("demo/services/payments.py", PAYMENTS_V2)
    repo.write("README.md", "# readme\n\nchanged outside demo\n")
    repo.commit("fee", "refactor(payments): store fee as a fraction", T0 + timedelta(hours=1))
    repo.write("demo/common/app.py", '"""Shared."""\n\nTIMEOUT_S = 5\n')
    repo.commit("shared", "fix(common): longer timeout", T0 + timedelta(hours=2))
    repo.write("demo/services/orders.py", '"""Orders."""\n\nPRICE = 12\n')
    repo.write("demo/services/inventory.py", '"""Inventory."""\n\nSTOCK = 3\n')
    repo.commit("orders", "feat(orders): raise price, add inventory", T0 + timedelta(hours=3))
    return repo


def make_repo_server(root: Path, **limits: Any) -> Any:
    return build_server(
        root,
        LAYOUT,
        lambda: KeywordRunbookSearch.from_dir(root / "runbooks"),
        RepoLimits(**limits),
        now=lambda: NOW,
    )
