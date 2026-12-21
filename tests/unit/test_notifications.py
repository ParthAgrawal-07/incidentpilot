"""Notifications (ADR-0047): what a finished run tells Slack and PagerDuty, and when."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from incidentpilot.adapters.notifiers import (
    PAGERDUTY_EVENTS_URL,
    Notifications,
    NotifierConfigError,
    PagerDutyNotifier,
    SlackNotifier,
    pagerduty_event,
    slack_escape,
    slack_message,
)
from incidentpilot.bootstrap import notifications, notifier
from incidentpilot.config import Settings
from incidentpilot.domain.confidence import Certainty
from incidentpilot.domain.models import Severity
from incidentpilot.domain.notify import MAX_TEXT, NoticeKind, RunNotice, notice_of, run_url
from incidentpilot.domain.plain import PlainSummary
from incidentpilot.domain.run import RunStatus
from tests.support.orchestration import Recorder, new_run, step
from tests.unit.test_incident_memory import ALERT, REPORT, Reporter, alert_run, resolved
from tests.unit.test_worker import make

HOOK = SecretStr("https://hooks.slack.com/services/T000/B000/secret")
KEY = SecretStr("a" * 32)
PLAIN = PlainSummary(
    what_happened="orders keeps more and more memory until it restarts",
    what_to_do="Roll back the cache change in orders.",
    how_sure="Fairly sure.",
    seen_before="This happened twice before on orders.",
)
SURE = REPORT.model_copy(update={"certainty": Certainty.HIGH, "plain": PLAIN})


def notice(**changes: Any) -> RunNotice:
    found = notice_of(resolved(SURE), "https://incidents.example.com/")
    assert found is not None
    return found.model_copy(update=changes)


# ---------- domain ----------


def test_a_diagnosed_run_carries_the_cause_and_the_plain_summary() -> None:
    run = resolved(SURE)
    found = notice_of(run, "https://incidents.example.com/")
    assert found is not None
    assert found.kind is NoticeKind.DIAGNOSED
    assert found.headline == "MemoryGrowth on orders: likely cause in orders (application)"
    assert found.root_cause == "the order cache is never evicted"
    assert found.certainty == "high"
    assert found.confidence == pytest.approx(0.8)
    assert found.what_to_do == "Roll back the cache change in orders."
    assert found.seen_before == "This happened twice before on orders."
    assert found.url == f"https://incidents.example.com/ui?run={run.id}"
    assert found.severity is Severity.WARNING


def test_the_dedup_key_is_the_same_for_every_run_about_one_firing_alert() -> None:
    first, second = notice_of(resolved(SURE)), notice_of(resolved(SURE))
    assert first is not None
    assert second is not None
    assert first.run_id != second.run_id
    assert first.dedup_key == second.dedup_key
    assert first.dedup_key.startswith("incidentpilot:MemoryGrowth:orders:")


def test_a_run_with_no_cause_is_inconclusive_and_has_no_confidence() -> None:
    empty = REPORT.model_copy(update={"root_cause": None, "service": None, "category": None})
    found = notice_of(resolved(empty))
    assert found is not None
    assert found.kind is NoticeKind.INCONCLUSIVE
    assert found.confidence is None
    assert found.headline == "MemoryGrowth on orders: no cause named, not enough evidence"


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (RunStatus.WAITING_APPROVAL, NoticeKind.NEEDS_APPROVAL),
        (RunStatus.FAILED, NoticeKind.FAILED),
        (RunStatus.PARTIAL, NoticeKind.DIAGNOSED),
    ],
)
def test_each_stopping_status_has_its_kind(status: RunStatus, kind: NoticeKind) -> None:
    found = notice_of(resolved(SURE, status))
    assert found is not None
    assert found.kind is kind


@pytest.mark.parametrize("status", [RunStatus.PENDING, RunStatus.RUNNING])
def test_a_run_still_going_is_not_announced(status: RunStatus) -> None:
    assert notice_of(resolved(SURE, status)) is None


def test_a_run_without_an_alert_is_not_announced() -> None:
    run = new_run(step("a")).model_copy(update={"status": RunStatus.SUCCEEDED})
    assert notice_of(run) is None


def test_long_text_is_clipped_and_whitespace_folded() -> None:
    long = REPORT.model_copy(update={"root_cause": "word\n\n  " * 400})
    found = notice_of(resolved(long))
    assert found is not None
    assert found.root_cause is not None
    assert len(found.root_cause) == MAX_TEXT
    assert "\n" not in found.root_cause
    assert found.root_cause.endswith("…")


def test_no_public_address_means_no_link() -> None:
    assert run_url(None, "x") is None
    assert run_url("", "x") is None
    assert run_url("https://a.example/", "x") == "https://a.example/ui?run=x"


# ---------- Slack ----------


def test_slack_text_cannot_mention_or_link() -> None:
    assert slack_escape("<!channel> <https://evil|click> & co") == (
        "&lt;!channel&gt; &lt;https://evil|click&gt; &amp; co"
    )


def test_the_slack_message_escapes_report_text_but_keeps_its_own_link() -> None:
    hostile = notice(what_happened="<!here> see <https://evil.example|this>")
    message = slack_message(hostile)
    text = message["blocks"][0]["text"]["text"]
    assert "<!here>" not in text
    assert "<https://evil.example|this>" not in text
    assert "&lt;!here&gt;" in text
    assert f"<{hostile.url}|Open the report>" in text
    assert "*Certainty:* high (80%)" in text
    assert message["unfurl_links"] is False


def test_the_slack_message_says_why_a_run_failed() -> None:
    failed = notice(kind=NoticeKind.FAILED, reason="worker failure: TimeoutError")
    text = slack_message(failed)["blocks"][0]["text"]["text"]
    assert "*Why it stopped:* worker failure: TimeoutError" in text
    assert "could not finish" in slack_message(failed)["text"]


async def test_slack_posts_to_the_webhook() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        await SlackNotifier(http, HOOK).notify(notice())
    assert len(sent) == 1
    assert str(sent[0].url) == HOOK.get_secret_value()
    assert json.loads(sent[0].content)["text"].startswith("MemoryGrowth on orders")


@pytest.mark.parametrize(
    "url", ["http://hooks.slack.com/services/x", "https://evil.example/services/x", ""]
)
def test_only_a_slack_webhook_is_accepted(url: str) -> None:
    with pytest.raises(NotifierConfigError, match="Slack incoming webhook"):
        SlackNotifier(httpx.AsyncClient(), SecretStr(url))


# ---------- PagerDuty ----------


def test_the_pagerduty_event_triggers_with_a_dedup_key_and_a_link() -> None:
    sure = notice(severity=Severity.CRITICAL)
    event = pagerduty_event(sure, "k" * 32)
    assert event["event_action"] == "trigger"
    assert event["routing_key"] == "k" * 32
    assert event["dedup_key"] == sure.dedup_key
    assert event["payload"]["severity"] == "critical"
    assert event["payload"]["source"] == "incidentpilot"
    assert event["payload"]["component"] == "orders"
    assert event["payload"]["class"] == "application"
    assert event["payload"]["custom_details"]["certainty"] == "high"
    assert "run_id" in event["payload"]["custom_details"]
    assert event["links"] == [{"href": sure.url, "text": "IncidentPilot report"}]


def test_a_pagerduty_summary_is_kept_under_its_limit() -> None:
    event = pagerduty_event(notice(alert_name="A" * 2000), "k" * 32)
    assert len(event["payload"]["summary"]) == 1024


def test_a_notice_without_a_link_sends_no_links() -> None:
    assert "links" not in pagerduty_event(notice(url=None), "k" * 32)


@pytest.mark.parametrize(
    ("severity", "pages"),
    [(Severity.INFO, False), (Severity.WARNING, False), (Severity.CRITICAL, True)],
)
async def test_pagerduty_pages_only_at_or_above_the_minimum(
    severity: Severity, pages: bool
) -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(202, json={"status": "success"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        await PagerDutyNotifier(http, KEY).notify(notice(severity=severity))
    assert bool(sent) is pages
    if pages:
        assert str(sent[0].url) == PAGERDUTY_EVENTS_URL


async def test_a_lower_minimum_pages_for_warnings() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(202)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        notifier_ = PagerDutyNotifier(http, KEY, min_severity=Severity.WARNING)
        await notifier_.notify(notice(severity=Severity.WARNING))
    assert len(sent) == 1


def test_a_routing_key_must_be_32_characters() -> None:
    with pytest.raises(NotifierConfigError, match="32 characters"):
        PagerDutyNotifier(httpx.AsyncClient(), SecretStr("short"))


# ---------- fan-out ----------


class Spy:
    def __init__(self, error: Exception | None = None, delay: float = 0.0) -> None:
        self.sent: list[RunNotice] = []
        self.error = error
        self.delay = delay

    async def notify(self, notice: RunNotice) -> None:
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        self.sent.append(notice)


async def test_one_failing_notifier_does_not_stop_the_others(
    caplog: pytest.LogCaptureFixture,
) -> None:
    good = Spy()
    secret = "https://hooks.slack.com/services/T/B/hidden"  # noqa: S105
    bad = Spy(RuntimeError(f"POST {secret} failed"))
    slow = Spy(delay=5.0)
    fan = Notifications([bad, slow, good], timeout_s=0.05)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.adapters.notifiers"):
        await fan.notify(notice())
    assert len(good.sent) == 1
    assert slow.sent == []
    assert any("RuntimeError" in m for m in caplog.messages)
    assert any("TimeoutError" in m for m in caplog.messages)
    assert all(secret not in m for m in caplog.messages)


# ---------- the worker ----------


async def test_the_worker_announces_a_finished_run() -> None:
    spy = Spy()
    worker, *_ = make(Reporter(), notifier=spy, public_url="https://incidents.example.com")
    run = alert_run()
    await worker.submit(run)
    finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert [n.run_id for n in spy.sent] == [str(run.id)]
    assert spy.sent[0].kind is NoticeKind.DIAGNOSED
    assert spy.sent[0].url == f"https://incidents.example.com/ui?run={run.id}"


async def test_the_worker_announces_a_failed_run() -> None:
    spy = Spy()
    worker, *_ = make(Recorder(script={"a": [RuntimeError("x")] * 10}), notifier=spy)
    await worker.submit(alert_run())
    finished = await worker.run_once()
    assert finished is not None
    assert finished.status is RunStatus.FAILED
    assert [n.kind for n in spy.sent] == [NoticeKind.FAILED]


async def test_a_notifier_failure_is_logged_and_the_run_still_finishes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker, _, store, _ = make(Reporter(), notifier=Spy(RuntimeError("slack down")))
    run = alert_run()
    await worker.submit(run)
    with caplog.at_level(logging.WARNING, logger="incidentpilot.worker"):
        finished = await worker.run_once()
    assert finished is not None
    assert store.runs[run.id].status is RunStatus.SUCCEEDED
    assert f"could not send the notice for run {run.id}" in caplog.messages


# ---------- settings and wiring ----------


def test_no_secrets_means_no_notifier() -> None:
    assert notifications(Settings(_env_file=None), httpx.AsyncClient()) is None


async def test_the_notifier_context_is_none_without_secrets() -> None:
    async with notifier(Settings(_env_file=None)) as found:
        assert found is None


def test_both_secrets_make_both_notifiers() -> None:
    settings = Settings(
        _env_file=None,
        slack_webhook_url=HOOK,
        pagerduty_routing_key=KEY,
        pagerduty_min_severity=Severity.WARNING,
    )
    found = notifications(settings, httpx.AsyncClient())
    assert found is not None
    assert [type(n).__name__ for n in found.notifiers] == ["SlackNotifier", "PagerDutyNotifier"]
    assert found.timeout_s == settings.notify_timeout_s


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://incidents.example.com/", "https://incidents.example.com"),
        ("  ", None),
        (None, None),
    ],
)
def test_the_public_url_is_tidied(value: str | None, expected: str | None) -> None:
    assert Settings(_env_file=None, public_url=value).public_url == expected


@pytest.mark.parametrize(
    "value", ["javascript:alert(1)", "incidents.example.com", "https://a.example/<x>"]
)
def test_a_public_url_that_is_not_a_web_address_is_refused(value: str) -> None:
    with pytest.raises(ValidationError, match="INCIDENTPILOT_PUBLIC_URL"):
        Settings(_env_file=None, public_url=value)


def test_the_alert_fixture_is_a_warning() -> None:
    # The PagerDuty default (critical only) is what keeps this fixture from paging.
    assert ALERT.severity is Severity.WARNING
