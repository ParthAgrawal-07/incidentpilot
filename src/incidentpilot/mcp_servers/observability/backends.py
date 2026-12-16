"""Thin async HTTP clients for Prometheus, Loki and Alertmanager.

They return the backends' own JSON, already checked for errors; the server turns it into cited,
capped results. One shared ``httpx.AsyncClient`` per process keeps connections pooled.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import httpx

NANOS = 1_000_000_000


class BackendError(Exception):
    """A backend refused the query or could not be reached. The message is safe to show."""


def _seconds(at: datetime) -> str:
    return f"{at.timestamp():.3f}"


def _nanos(at: datetime) -> str:
    return str(int(at.timestamp() * NANOS))


async def _get_json(http: httpx.AsyncClient, name: str, url: str, params: dict[str, str]) -> Any:
    try:
        response = await http.get(url, params=params)
    except httpx.HTTPError as exc:
        msg = f"{name} is unreachable: {type(exc).__name__}"
        raise BackendError(msg) from exc
    try:
        body = response.json()
    except ValueError as exc:
        msg = f"{name} returned HTTP {response.status_code} with a body that is not JSON"
        raise BackendError(msg) from exc
    if response.status_code >= 400 or (isinstance(body, dict) and body.get("status") == "error"):
        detail = body.get("error", "") if isinstance(body, dict) else ""
        msg = f"{name} rejected the query (HTTP {response.status_code}): {detail}".rstrip(": ")
        raise BackendError(msg)
    return body


@dataclass(frozen=True)
class PrometheusBackend:
    http: httpx.AsyncClient
    base_url: str

    async def query_range(
        self, promql: str, start: datetime, end: datetime, step_s: float
    ) -> list[dict[str, Any]]:
        """The matrix result of a range query: ``[{"metric": {...}, "values": [[t, "v"]]}]``."""
        body = await _get_json(
            self.http,
            "prometheus",
            f"{self.base_url.rstrip('/')}/api/v1/query_range",
            {
                "query": promql,
                "start": _seconds(start),
                "end": _seconds(end),
                "step": f"{step_s:g}",
            },
        )
        data = body.get("data", {})
        if data.get("resultType") != "matrix":
            msg = f"prometheus returned {data.get('resultType')!r} instead of a matrix"
            raise BackendError(msg)
        return cast(list[dict[str, Any]], data.get("result", []))


@dataclass(frozen=True)
class LokiBackend:
    http: httpx.AsyncClient
    base_url: str

    async def query_range(
        self, logql: str, start: datetime, end: datetime, limit: int
    ) -> list[dict[str, Any]]:
        """Streams of a log query, newest first: ``[{"stream": {...}, "values": [[ns, line]]}]``."""
        body = await _get_json(
            self.http,
            "loki",
            f"{self.base_url.rstrip('/')}/loki/api/v1/query_range",
            {
                "query": logql,
                "start": _nanos(start),
                "end": _nanos(end),
                "limit": str(limit),
                "direction": "backward",
            },
        )
        data = body.get("data", {})
        if data.get("resultType") != "streams":
            msg = "search_logs needs a log query (LogQL that selects lines), not a metric query"
            raise BackendError(msg)
        return cast(list[dict[str, Any]], data.get("result", []))


@dataclass(frozen=True)
class AlertmanagerBackend:
    http: httpx.AsyncClient
    base_url: str

    async def active_alerts(self) -> list[dict[str, Any]]:
        """Alerts that are firing and neither silenced nor inhibited."""
        body = await _get_json(
            self.http,
            "alertmanager",
            f"{self.base_url.rstrip('/')}/api/v2/alerts",
            {"active": "true", "silenced": "false", "inhibited": "false"},
        )
        if not isinstance(body, list):
            msg = "alertmanager returned something other than a list of alerts"
            raise BackendError(msg)
        return cast(list[dict[str, Any]], body)


@dataclass(frozen=True)
class ObservabilityBackends:
    prometheus: PrometheusBackend
    loki: LokiBackend
    alertmanager: AlertmanagerBackend

    @classmethod
    def over(
        cls, http: httpx.AsyncClient, prometheus_url: str, loki_url: str, alertmanager_url: str
    ) -> ObservabilityBackends:
        return cls(
            PrometheusBackend(http, prometheus_url),
            LokiBackend(http, loki_url),
            AlertmanagerBackend(http, alertmanager_url),
        )
