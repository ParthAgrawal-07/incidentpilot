"""Notifiers: Slack and PagerDuty (ADR-0047).

* ``SlackNotifier`` posts to a Slack incoming webhook. Text from the report is escaped, so a
  claim cannot ping a channel or hide a link (Slack reads ``<...>`` as a mention or a link).
* ``PagerDutyNotifier`` sends a PagerDuty Events API v2 ``trigger``. Its ``dedup_key`` is the
  same for every run about the same firing alert, so a re-run updates one PagerDuty incident
  instead of opening another. Only alerts at or above ``min_severity`` page anyone.
* ``Notifications`` sends one notice to all of them, with a timeout each, and logs failures
  without raising: a run is already finished and saved when it is announced.

Both speak plain HTTPS with httpx. The webhook URL and the routing key are secrets.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

import httpx
from pydantic import SecretStr

from incidentpilot.domain.models import Severity
from incidentpilot.domain.notify import NoticeKind, RunNotice
from incidentpilot.domain.ports.notifier import Notifier

logger = logging.getLogger(__name__)

SLACK_HOSTS = ("https://hooks.slack.com/", "https://hooks.slack-gov.com/")
PAGERDUTY_EVENTS_URL = "https://events.pagerduty.com/v2/enqueue"
SEVERITY_ORDER = {Severity.INFO: 0, Severity.WARNING: 1, Severity.CRITICAL: 2}
PAGERDUTY_SEVERITY = {
    Severity.INFO: "info",
    Severity.WARNING: "warning",
    Severity.CRITICAL: "critical",
}
SUMMARY_LIMIT = 1024
"""PagerDuty refuses a payload summary longer than this."""


class NotifierConfigError(ValueError):
    """A notifier is set up with a value that cannot be right."""


def slack_escape(text: str) -> str:
    """Text as Slack shows it literally: no mentions, no links, no formatting control."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_message(notice: RunNotice) -> dict[str, Any]:
    """The Slack message for a notice: a headline and the plain summary."""
    lines = [f"*{slack_escape(notice.headline)}*"]
    for label, value in (
        ("What happened", notice.what_happened),
        ("What to do", notice.what_to_do),
        ("Seen before", notice.seen_before),
        ("Why it stopped", notice.reason if notice.kind is NoticeKind.FAILED else None),
    ):
        if value:
            lines.append(f"*{label}:* {slack_escape(value)}")
    if notice.certainty:
        sure = f"{notice.certainty.replace('_', ' ')}"
        if notice.confidence is not None:
            sure += f" ({notice.confidence:.0%})"
        lines.append(f"*Certainty:* {sure}")
    if notice.url:
        lines.append(f"<{notice.url}|Open the report>")
    text = "\n".join(lines)
    return {
        "text": slack_escape(notice.headline),
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}],
        "unfurl_links": False,
        "unfurl_media": False,
    }


class SlackNotifier:
    def __init__(self, http: httpx.AsyncClient, webhook_url: SecretStr) -> None:
        if not webhook_url.get_secret_value().startswith(SLACK_HOSTS):
            msg = "the Slack webhook URL must be a Slack incoming webhook (https://hooks.slack.com/...)"
            raise NotifierConfigError(msg)
        self._http = http
        self._url = webhook_url

    async def notify(self, notice: RunNotice) -> None:
        response = await self._http.post(self._url.get_secret_value(), json=slack_message(notice))
        response.raise_for_status()


def pagerduty_event(notice: RunNotice, routing_key: str) -> dict[str, Any]:
    """The Events API v2 ``trigger`` for a notice."""
    details: dict[str, Any] = {
        key: value
        for key, value in (
            ("kind", notice.kind.value),
            ("root_cause", notice.root_cause),
            ("service", notice.service),
            ("category", notice.category),
            ("certainty", notice.certainty),
            ("confidence", notice.confidence),
            ("what_happened", notice.what_happened),
            ("what_to_do", notice.what_to_do),
            ("seen_before", notice.seen_before),
            ("run_id", notice.run_id),
        )
        if value is not None
    }
    event: dict[str, Any] = {
        "routing_key": routing_key,
        "event_action": "trigger",
        "dedup_key": notice.dedup_key,
        "payload": {
            "summary": notice.headline[:SUMMARY_LIMIT],
            "source": "incidentpilot",
            "severity": PAGERDUTY_SEVERITY[notice.severity],
            "component": notice.service or notice.alert_service,
            "class": notice.category or notice.kind.value,
            "custom_details": details,
        },
    }
    if notice.url:
        event["links"] = [{"href": notice.url, "text": "IncidentPilot report"}]
    return event


class PagerDutyNotifier:
    def __init__(
        self,
        http: httpx.AsyncClient,
        routing_key: SecretStr,
        *,
        min_severity: Severity = Severity.CRITICAL,
        url: str = PAGERDUTY_EVENTS_URL,
    ) -> None:
        if len(routing_key.get_secret_value().strip()) != 32:
            msg = "a PagerDuty routing (integration) key is 32 characters long"
            raise NotifierConfigError(msg)
        self._http = http
        self._key = routing_key
        self._min = min_severity
        self._url = url

    async def notify(self, notice: RunNotice) -> None:
        if SEVERITY_ORDER[notice.severity] < SEVERITY_ORDER[self._min]:
            return
        response = await self._http.post(
            self._url, json=pagerduty_event(notice, self._key.get_secret_value().strip())
        )
        response.raise_for_status()


class Notifications:
    """Every configured notifier, each given its own timeout; failures are logged only."""

    def __init__(self, notifiers: Sequence[Notifier], timeout_s: float = 10.0) -> None:
        self.notifiers = tuple(notifiers)
        self.timeout_s = timeout_s

    async def notify(self, notice: RunNotice) -> None:
        await asyncio.gather(*(self._one(n, notice) for n in self.notifiers))

    async def _one(self, notifier: Notifier, notice: RunNotice) -> None:
        try:
            async with asyncio.timeout(self.timeout_s):
                await notifier.notify(notice)
        except Exception as exc:  # a notice is best effort, never a reason to fail
            # The exception text can hold the webhook URL, so log only its type.
            logger.warning(
                "%s could not send the notice for run %s: %s",
                type(notifier).__name__,
                notice.run_id,
                type(exc).__name__,
            )
