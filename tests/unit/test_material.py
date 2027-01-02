"""Reading what people paste about their own incident (ADR-0072)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from incidentpilot.domain.material import (
    MAX_ENTRY,
    Material,
    read_changes,
    read_logs,
    read_metrics,
    slug,
    time_in,
)

START = datetime(2026, 12, 31, 23, 50, tzinfo=UTC)


def material(**given_: object) -> Material:
    base = {"service": "checkout", "calls": ("payments", "stock"), "started_at": START}
    return Material.model_validate({**base, **given_})


@pytest.mark.parametrize(
    ("line", "at"),
    [
        ("2026-12-31T23:50:01Z ERROR x", datetime(2026, 12, 31, 23, 50, 1, tzinfo=UTC)),
        ("2026-12-31 23:50:01,250 ERROR x", datetime(2026, 12, 31, 23, 50, 1, 250000, tzinfo=UTC)),
        ("2027-01-01T05:20:01.5+05:30 x", datetime(2026, 12, 31, 23, 50, 1, 500000, tzinfo=UTC)),
        ("2026/12/31 23:50:01 [error] 7#7: x", datetime(2026, 12, 31, 23, 50, 1, tzinfo=UTC)),
        ('1.2.3.4 - - [31/Dec/2026:18:50:01 -0500] "GET /"', START + timedelta(seconds=1)),
        ("Dec 31 23:50:01 host app[3]: x", START + timedelta(seconds=1)),
        ("Jan  1 00:10:00 host app[3]: x", datetime(2027, 1, 1, 0, 10, tzinfo=UTC)),
        ("[23:50:01] x", START + timedelta(seconds=1)),
        ("00:05:00.123 x", datetime(2027, 1, 1, 0, 5, 0, 123000, tzinfo=UTC)),
        ("Date:   Thu Dec 31 23:50:01 2026 +0000", START + timedelta(seconds=1)),
        ("no time in here", None),
        ("2026-13-45T99:00:00Z x", None),
    ],
)
def test_times_are_read_as_tools_print_them(line: str, at: datetime | None) -> None:
    assert time_in(line, START) == at


def test_a_start_in_another_zone_gives_the_same_times() -> None:
    india = START.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert time_in("23:50:01 x", india) == START + timedelta(seconds=1)


def test_a_stack_trace_stays_with_its_error() -> None:
    logs = """
2026-12-31 23:50:02 ERROR charge failed
Traceback (most recent call last):
  File "pay.py", line 3, in charge
ValueError: fee must be between 0 and 100
2026-12-31 23:50:03 INFO next request
"""
    first, second = read_logs(material(logs=logs))
    assert first.level == "error"
    assert first.trouble
    assert first.text.endswith("ValueError: fee must be between 0 and 100")
    assert (second.level, second.trouble) == ("info", False)


def test_json_lines_say_their_service_level_and_time() -> None:
    logs = "\n".join(
        [
            '{"ts": 1798761002.5, "level": "WARN", "service": "Payments", "message": "slow query"}',
            '{"time": 1798761002500, "severity": "fatal", "msg": "out of memory"}',
            'stock-1  | {"timestamp": "2026-12-31T23:50:03Z", "level": "info", "msg": "ok"}',
            '{"broken": ',
        ]
    )
    payments, own, stock = read_logs(material(logs=logs))[:3]
    assert (payments.service, payments.level) == ("payments", "warning")
    assert payments.at == own.at == datetime.fromtimestamp(1798761002.5, UTC)
    assert (own.service, own.level) == ("checkout", "critical")
    assert (stock.service, stock.at) == ("stock", START + timedelta(seconds=3))


@pytest.mark.parametrize(
    ("line", "service"),
    [
        ("payments | 23:50:01 ERROR x", "payments"),
        ("[stock] ERROR x", "stock"),
        ("payments: ERROR x", "payments"),
        ('level=error service="payments" msg=x', "payments"),
        ("level=error service=unknown-thing msg=x", "checkout"),
        ("ERROR call to payments failed", "checkout"),  # about payments, logged by checkout
        ("ERROR x", "checkout"),
    ],
)
def test_a_line_belongs_to_the_service_that_logged_it(line: str, service: str) -> None:
    (entry,) = read_logs(material(logs=line))
    assert entry.service == service


def test_logs_without_times_are_all_kept() -> None:
    entries = read_logs(material(logs="ERROR one\n\nERROR two\n"))
    assert [entry.text for entry in entries] == ["ERROR one", "ERROR two"]
    assert all(entry.at == START and not entry.timed for entry in entries)


def test_a_metrics_table_from_a_dashboard() -> None:
    table = (
        '"Time","checkout error rate","payments p95 (ms)","note"\n'
        "2026-12-31 23:49:00,0.5 %,120,a\n"
        '2026-12-31 23:51:00,31 %,"1,450",b\n'
        "not a time,1,1,c\n"
    )
    errors, latency = read_metrics(material(metrics=table))
    assert (errors.service, latency.service) == ("checkout", "payments")
    assert [value for _, value in errors.points] == [0.5, 31.0]
    assert [value for _, value in latency.points] == [120.0, 1450.0]


@pytest.mark.parametrize("separator", ["\t", ";", ","])
def test_the_separator_is_found(separator: str) -> None:
    table = "\n".join(separator.join(row) for row in (("t", "cpu"), ("1798761000", "3")))
    (series,) = read_metrics(material(metrics=table))
    assert series.points == ((datetime.fromtimestamp(1798761000, UTC), 3.0),)


@pytest.mark.parametrize("table", ["", "only a header,x", "a,b\n,", 'a,"b\n1,2'])
def test_a_table_that_is_none_gives_nothing(table: str) -> None:
    assert read_metrics(material(metrics=table)) == ()


def test_changes_from_git_log_or_one_on_each_line() -> None:
    log = (
        "commit 1a2b3c4d5e6f\nAuthor: Ada\nDate:   Thu Dec 31 23:30:00 2026 +0000\n\n"
        "    payments: new fee rule\n\ncommit 9f8e7d6c5b4a\n\n    tidy\n"
    )
    fee, tidy = read_changes(material(changes=log))
    assert (fee.service, fee.commit) == ("payments", "1a2b3c4d5e6f")
    assert fee.at == START - timedelta(minutes=20)
    assert (tidy.service, tidy.at) == ("checkout", None)

    lines = "1a2b3c4 raise the pool size\n23:40:00 deployed stock 4.2\nturned on the new cache\n"
    pool, deploy, cache = read_changes(material(changes=lines))
    assert pool.commit == "1a2b3c4"
    assert (deploy.service, deploy.at) == ("stock", START - timedelta(minutes=10))
    assert cache.at is None


def test_the_catalog_holds_this_incidents_services_only() -> None:
    catalog = material(calls=("payments", "payments", "checkout")).catalog()
    assert catalog.names == ("checkout", "payments")
    assert catalog.dependencies("checkout") == ("payments",)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Checkout API", "checkout-api"),
        ("2048", "service-2048"),
        ("支払い", "service"),
        ("é", "service"),
    ],
)
def test_any_name_becomes_one_the_catalog_takes(name: str, expected: str) -> None:
    assert slug(name) == expected
    assert material(service=slug(name)).service == expected


@given(name=st.text(min_size=1, max_size=80))
def test_every_slug_is_a_service_name(name: str) -> None:
    assert material(service=slug(name), calls=()).catalog().names == (slug(name),)


@given(
    text=st.lists(
        st.one_of(
            st.text(max_size=60),
            st.sampled_from(
                ["2026-12-31 23:50:01 ERROR x", '{"ts": 1e999}', "commit abcdef1", "a,b"]
            ),
        ),
        max_size=12,
    ).map("\n".join)
)
def test_nothing_anyone_pastes_breaks_the_reading(text: str) -> None:
    given_ = material(logs=text, metrics=text, changes=text)
    for entry in read_logs(given_):
        assert entry.at.tzinfo is not None
        assert 0 < len(entry.text) <= MAX_ENTRY
        assert entry.service in {"checkout", "payments", "stock"}
    for series in read_metrics(given_):
        assert series.points
    for change in read_changes(given_):
        assert change.text
