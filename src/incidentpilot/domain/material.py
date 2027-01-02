"""What a person gives us about their own incident: logs, metrics and changes (ADR-0072).

People paste what they have, in whatever shape their tools print it. This module reads it into
lines, series and changes, each with a time and the service it belongs to, so that the same agents
that ask Loki and Prometheus can ask this instead. It guesses little and never refuses a line: one
it cannot place in time is kept, and says so.

Everything here is pure, and every pattern is anchored or bounded, because the text comes from
outside.
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo, ServiceName

LOGS_SOURCE = "your logs"
METRICS_SOURCE = "your metrics"
CHANGES_SOURCE = "your changes"
"""Where evidence says it came from, in place of loki, prometheus and git."""

MAX_LOGS = 200_000
MAX_METRICS = 60_000
MAX_CHANGES = 30_000
"""Characters. About 2,000 log lines, and more than a run can show a model anyway."""
MAX_CALLS = 6
MAX_ENTRY = 4_000
"""Characters of one log entry, stack trace included."""
MAX_SERIES = 40

_HEAD = 120
"""How far into a line its time, level and service are looked for."""
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = "|".join(_MONTHS)
_ISO = re.compile(
    r"(\d{4})[-/](\d\d)[-/](\d\d)[T ](\d\d):(\d\d)(?::(\d\d)(?:[.,](\d{1,9}))?)?"
    r" ?(Z|[+-]\d\d:?\d\d)?(?!\d)"
)
_ACCESS_LOG = re.compile(
    rf"(\d\d)/({_MONTH})/(\d{{4}}):(\d\d):(\d\d):(\d\d) ([+-]\d{{4}})", re.IGNORECASE
)
_SYSLOG = re.compile(rf"\b({_MONTH}) {{1,2}}(\d{{1,2}}) (\d\d):(\d\d):(\d\d)\b", re.IGNORECASE)
_CLOCK = re.compile(r"^\W{0,2}(\d\d):(\d\d):(\d\d)(?:[.,](\d{1,9}))?(?!\d)")
_GIT_DATE = re.compile(
    rf"\b({_MONTH}) (\d{{1,2}}) (\d\d):(\d\d):(\d\d) (\d{{4}}) ([+-]\d{{4}})", re.IGNORECASE
)
_LEVEL = re.compile(
    r"\b(trace|debug|info|notice|warn|warning|error|err|critical|crit|fatal|panic|severe)\b",
    re.IGNORECASE,
)
_LEVELS = {
    "warn": "warning",
    "err": "error",
    "severe": "error",
    "crit": "critical",
    "fatal": "critical",
    "panic": "critical",
}
_TROUBLE = re.compile(
    r"(?i)(error|exception|timeout|timed out|refused|fail|panic|killed|traceback)"
)
_SAYS_SERVICE = re.compile(r"\b(?:service|app|container|svc)[=:]\s?\"?([A-Za-z0-9_.-]{1,60})")
_TIME_KEYS = ("timestamp", "@timestamp", "time", "ts", "datetime", "date")
_LEVEL_KEYS = ("level", "severity", "lvl", "levelname")
_SERVICE_KEYS = ("service", "service.name", "app", "container", "svc")
_COMMIT = re.compile(r"^commit ([0-9a-f]{7,40})\b")
_SHORT_COMMIT = re.compile(r"^\W{0,3}([0-9a-f]{7,40})\b")

PROBLEMS = frozenset({"warning", "error", "critical"})


def slug(name: str) -> str:
    """``Checkout API`` -> ``checkout-api``: a name the catalog and the plans accept."""
    plain = "".join(c if c.isascii() and c.isalnum() else "-" for c in name.lower())
    joined = "-".join(part for part in plain.split("-") if part)
    return (joined if joined[:1].isalpha() else f"service-{joined}".rstrip("-"))[:40].rstrip("-")


class Material(BaseModel):
    """Everything a person gave for one investigation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: ServiceName
    calls: tuple[ServiceName, ...] = Field(default=(), max_length=MAX_CALLS)
    """Services it calls, which may be the real cause."""
    started_at: datetime
    logs: str = Field(default="", max_length=MAX_LOGS)
    metrics: str = Field(default="", max_length=MAX_METRICS)
    changes: str = Field(default="", max_length=MAX_CHANGES)

    def catalog(self) -> ServiceCatalog:
        """The services of this incident. Nobody else's are in it."""
        others = tuple(dict.fromkeys(name for name in self.calls if name != self.service))
        return ServiceCatalog.of(
            ServiceInfo(name=self.service, depends_on=others),
            *(ServiceInfo(name=name) for name in others),
        )


class Entry(BaseModel):
    """One log entry, with the stack trace that followed it."""

    model_config = ConfigDict(frozen=True)

    at: datetime
    timed: bool = True
    """False when the entry says no time; ``at`` is then the start of the incident."""
    service: str
    level: str | None = None
    text: str

    @property
    def trouble(self) -> bool:
        if self.level is not None and self.level not in PROBLEMS:
            return False
        return self.level in PROBLEMS or _TROUBLE.search(self.text) is not None


class Series(BaseModel):
    """One column of the metrics table."""

    model_config = ConfigDict(frozen=True)

    name: str
    service: str
    points: tuple[tuple[datetime, float], ...]


class Change(BaseModel):
    """One commit, deploy or setting that changed."""

    model_config = ConfigDict(frozen=True)

    at: datetime | None
    service: str
    text: str
    commit: str | None = None


def _instant(
    year: int, month: int, day: int, clock: Sequence[str | None], zone: str | None
) -> datetime | None:
    hour, minute, second, fraction = (*clock, None, None)[:4]
    micro = int(((fraction or "") + "000000")[:6])
    try:
        at = datetime(year, month, day, int(hour or 0), int(minute or 0), int(second or 0), micro)
    except ValueError:  # the 31st of June, or 25:00
        return None
    at = at.replace(tzinfo=UTC)
    if zone and zone != "Z":
        digits = zone.replace(":", "")
        offset = timedelta(hours=int(digits[1:3]), minutes=int(digits[3:5]))
        at = at - offset if zone[0] == "+" else at + offset
    return at


def _month(name: str) -> int:
    return _MONTHS.index(name.lower()) + 1


def time_in(text: str, near: datetime) -> datetime | None:
    """The first time in ``text``. One without a zone is read as UTC, and one without a date or a
    year gets the one that puts it closest to ``near``."""
    near = near.astimezone(UTC)
    if m := _ISO.search(text):
        year, month, day, *clock, zone = m.groups()
        return _instant(int(year), int(month), int(day), clock, zone)
    if m := _ACCESS_LOG.search(text):
        day, name, year, *clock, zone = m.groups()
        return _instant(int(year), _month(name), int(day), clock, zone)
    if m := _GIT_DATE.search(text):
        name, day, hour, minute, second, year, zone = m.groups()
        return _instant(int(year), _month(name), int(day), (hour, minute, second), zone)
    if m := _SYSLOG.search(text):
        name, day, *clock = m.groups()
        years = (near.year - 1, near.year, near.year + 1)
        return _closest((_instant(y, _month(name), int(day), clock, None) for y in years), near)
    if m := _CLOCK.search(text):
        days = (near.date() + timedelta(days=n) for n in (-1, 0, 1))
        return _closest((_instant(d.year, d.month, d.day, m.groups(), None) for d in days), near)
    return None


def _closest(found: Iterable[datetime | None], near: datetime) -> datetime | None:
    known = [at for at in found if at is not None]
    return min(known, key=lambda at: abs(at - near), default=None)


def _from_epoch(number: float) -> datetime | None:
    """Seconds, milliseconds, microseconds or nanoseconds since 1970, told apart by their size."""
    if not math.isfinite(number):
        return None
    for scale in (1.0, 1e3, 1e6, 1e9):
        if 1e9 <= number / scale < 1e10:
            return datetime.fromtimestamp(number / scale, UTC)
    return None


def _moment(value: object, near: datetime) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return _from_epoch(float(value))
    if not isinstance(value, str):
        return None
    try:
        return _from_epoch(float(value))
    except ValueError:
        return time_in(value[:_HEAD], near)


def _record(line: str) -> dict[str, JsonValue] | None:
    """A JSON log line, also one that a tool put a prefix in front of."""
    start = line.find("{")
    if not 0 <= start <= _HEAD or not line.rstrip().endswith("}"):
        return None
    try:
        found = json.loads(line[start:])
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _first(record: dict[str, JsonValue], keys: Sequence[str]) -> JsonValue:
    return next((record[key] for key in keys if record.get(key) is not None), None)


def _level(word: str) -> str:
    lowered = word.lower()
    return _LEVELS.get(lowered, lowered)


class _Names:
    """Finds which of the known services a text is about."""

    def __init__(self, services: Sequence[str], default: str) -> None:
        self._known = frozenset(services)
        self._default = default
        names = "|".join(re.escape(name) for name in sorted(self._known, key=len, reverse=True))
        # At the start of a line: "orders | ...", "[orders] ...", "orders-1  | ...", "orders: ...".
        self._leads = re.compile(rf"^\W{{0,2}}({names})(?:-\d+)?\s{{0,20}}[\]|:]", re.IGNORECASE)
        self._anywhere = re.compile(rf"(?<![\w-])({names})(?![\w-])", re.IGNORECASE)

    def said(self, name: object) -> str | None:
        found = slug(name) if isinstance(name, str) and name.strip() else None
        return found if found in self._known else None

    def of_line(self, line: str) -> str:
        if (m := _SAYS_SERVICE.search(line)) and (found := self.said(m.group(1))):
            return found
        m = self._leads.search(line[:_HEAD])
        return m.group(1).lower() if m else self._default

    def of_text(self, text: str) -> str:
        m = self._anywhere.search(text)
        return m.group(1).lower() if m else self._default


def _names(material: Material) -> _Names:
    return _Names((material.service, *material.calls), material.service)


def read_logs(material: Material) -> tuple[Entry, ...]:
    """The log entries, in the order they were given. A line with no time of its own belongs to the
    entry before it, as the lines of a stack trace do, once the log has shown that it has times."""
    names, near = _names(material), material.started_at
    entries: list[Entry] = []
    for raw in material.logs.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        record = _record(line)
        if record is not None:
            at = _moment(_first(record, _TIME_KEYS), near) or time_in(line[:_HEAD], near)
            level, said = _first(record, _LEVEL_KEYS), _first(record, _SERVICE_KEYS)
            service = names.said(said) or names.of_line(line[: line.find("{")])
        else:
            at = time_in(line[:_HEAD], near)
            found = _LEVEL.search(line[:_HEAD])
            level, service = found.group(1) if found else None, names.of_line(line)
        if at is None and record is None and entries and entries[-1].timed:
            last = entries[-1]
            if len(last.text) < MAX_ENTRY:
                text = f"{last.text}\n{line}"[:MAX_ENTRY]
                entries[-1] = last.model_copy(update={"text": text})
            continue
        entries.append(
            Entry(
                at=at or near,
                timed=at is not None,
                service=service,
                level=_level(level) if isinstance(level, str) else None,
                text=line[:MAX_ENTRY],
            )
        )
    return tuple(entries)


def _number(cell: str) -> float | None:
    """``1,234.5``, ``12 %`` or ``350 ms`` as a number; the unit stays in the column's name."""
    m = re.match(r"^\s{0,9}(-?\d[\d,]{0,20}(?:\.\d{1,20})?(?:[eE][+-]?\d{1,3})?)", cell)
    if m is None:
        return None
    try:
        value = float(m.group(1).replace(",", ""))
    except ValueError:  # pragma: no cover - the pattern only matches numbers
        return None
    return value if math.isfinite(value) else None


def read_metrics(material: Material) -> tuple[Series, ...]:
    """A table with the time in its first column and one metric in each other column, as Grafana and
    spreadsheets export it. Separated by commas, semicolons or tabs."""
    lines = [line for line in material.metrics.splitlines() if line.strip()]
    if len(lines) < 2:
        return ()
    separator = max("\t;,", key=lines[0].count)
    names, near = _names(material), material.started_at
    try:
        rows = list(csv.reader(lines, delimiter=separator))
    except csv.Error:
        return ()
    header, body = rows[0], rows[1:]
    found: list[Series] = []
    for column in range(1, min(len(header), MAX_SERIES + 1)):
        points = []
        for row in body:
            at = _moment(row[0].strip(), near) if row else None
            value = _number(row[column]) if column < len(row) else None
            if at is not None and value is not None:
                points.append((at, value))
        if points:
            name = header[column].strip()[:_HEAD] or f"column {column + 1}"
            ordered = tuple(sorted(points))
            found.append(Series(name=name, service=names.of_text(name), points=ordered))
    return tuple(found)


def read_changes(material: Material) -> tuple[Change, ...]:
    """Commits as ``git log`` prints them, or one change on each line."""
    names, near = _names(material), material.started_at
    lines = [line.rstrip() for line in material.changes.splitlines() if line.strip()]
    blocks: list[list[str]] = []
    whole = any(_COMMIT.match(line) for line in lines)
    for line in lines:
        if not whole or not blocks or _COMMIT.match(line):
            blocks.append([line])
        else:
            blocks[-1].append(line)
    changes = []
    for block in blocks:
        text = "\n".join(block)[:MAX_ENTRY]
        sha = _COMMIT.match(text) or _SHORT_COMMIT.match(text)
        at = time_in(text, near)
        commit = sha.group(1) if sha and re.search(r"\d", sha.group(1)) else None
        changes.append(Change(at=at, service=names.of_text(text), text=text, commit=commit))
    return tuple(changes)
