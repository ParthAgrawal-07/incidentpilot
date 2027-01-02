"""People who signed up, and the runs they started (ADR-0038)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from incidentpilot.domain.plans import Plan


class Account(BaseModel):
    """Who a session belongs to. The password lives with the identity provider, never here."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    email: str
    two_factor: bool = False
    """Signing in takes a code from an authenticator app as well (ADR-0061)."""
    plan: Plan = Plan.FREE
    """Ours to change, never the person's (ADR-0073)."""


class Device(BaseModel):
    """One place where a person is signed in (ADR-0068)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    """Such as "Chrome on Windows"; empty when the browser did not say."""
    opened_at: datetime
    last_seen_at: datetime
    """To the hour or so: it is not written at every request."""
    current: bool = False
    """The one that asks."""


# Many browsers also name the ones they come from, so the more particular name stands first.
_BROWSERS = (
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("SamsungBrowser/", "Samsung Internet"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("Chrome/", "Chrome"),
    ("CriOS/", "Chrome"),
    ("Safari/", "Safari"),
)
_SYSTEMS = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("CrOS", "ChromeOS"),
    ("Macintosh", "Mac"),
    ("Linux", "Linux"),
)


def device_name(user_agent: str | None) -> str:
    """The browser and the system, and nothing finer: enough to know one's own devices by."""
    said = user_agent or ""
    browser = next((name for sign, name in _BROWSERS if sign in said), "")
    system = next((name for sign, name in _SYSTEMS if sign in said), "")
    return " on ".join(part for part in (browser, system) if part)


class StartedRun(BaseModel):
    """One line of a person's history."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    preset: str
    started_at: datetime
