"""Feature flags: parts of the live server that can be switched while it runs (ADR-0060).

A flag can only switch off what the deployment has: with no Cognito pool there are no accounts,
whatever ``sign_up`` says. A flag that was never set has its default, so an empty store changes
nothing.
"""

from __future__ import annotations

from enum import StrEnum


class Flag(StrEnum):
    DEMO = "demo"
    """The live demo on the front page. Off: it says it is offline; a demo in progress finishes."""

    OWN_KEY = "own_key"
    """Demos on a visitor's own Groq key."""

    SIGN_UP = "sign_up"
    """New accounts. Off: people who have one still sign in."""

    TWO_FACTOR = "two_factor"
    """Offer two-factor sign-in (ADR-0061). Off until the Cognito pool allows authenticator apps.
    People who already use it go on using it either way."""

    OWN_INCIDENTS = "own_incidents"
    """Let signed-in people investigate their own incidents (ADR-0072). Off until the site is ready
    for customers. Investigations in progress finish, and reports stay readable, either way."""


DEFAULTS: dict[Flag, bool] = {
    Flag.DEMO: True,
    Flag.OWN_KEY: True,
    Flag.SIGN_UP: True,
    Flag.TWO_FACTOR: False,
    Flag.OWN_INCIDENTS: False,
}
