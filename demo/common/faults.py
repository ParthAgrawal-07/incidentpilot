"""Fault injection for the demo services.

The demo exists to be broken on purpose. Faults are switched on over HTTP, expire on their own,
and leave only the evidence a real incident would leave (metrics, logs, errors). Nothing here
logs or exports which fault is active, so IncidentPilot has to find it from the evidence.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FaultType(StrEnum):
    LATENCY = "latency"
    ERROR_RATE = "error_rate"
    MEMORY_LEAK = "memory_leak"
    BAD_CONFIG = "bad_config"
    DEPENDENCY_TIMEOUT = "dependency_timeout"
    SLOW_QUERY = "slow_query"
    QUIET_LOGS = "quiet_logs"
    """The service writes no log lines, as if its log shipping broke."""
    QUIET_METRICS = "quiet_metrics"
    """/metrics answers with no samples: the scrape succeeds, so ``up`` stays 1."""
    LOG_NOISE = "log_noise"
    """A healthy service logs a misleading error on some requests; it still answers fine."""


# Default parameters per fault, overridable in the request's params.
DEFAULT_PARAMS: dict[FaultType, dict[str, float | str]] = {
    FaultType.LATENCY: {"ms": 800.0},
    FaultType.ERROR_RATE: {"rate": 0.5},
    FaultType.MEMORY_LEAK: {"mb_per_request": 1.0},
    FaultType.BAD_CONFIG: {"key": "fee_percent", "value": "-5"},
    FaultType.DEPENDENCY_TIMEOUT: {"target": "*"},
    FaultType.SLOW_QUERY: {"ms": 1500.0},
    FaultType.QUIET_LOGS: {},
    FaultType.QUIET_METRICS: {},
    FaultType.LOG_NOISE: {"message": "cache refresh failed: connection reset", "rate": 0.5},
}


class FaultSpec(BaseModel):
    """Body of POST /inject-fault."""

    model_config = ConfigDict(extra="forbid")

    type: FaultType
    params: dict[str, float | str] = Field(default_factory=dict)
    duration_s: float = Field(default=300.0, gt=0, le=3600)


class ActiveFault(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: FaultType
    params: dict[str, float | str]
    expires_at: float


class FaultInjector:
    """Holds the active faults of one service and answers "what should this request suffer?"."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self._clock = clock
        self._rng = rng or random.Random()
        self._faults: dict[FaultType, ActiveFault] = {}
        self._leaked: list[bytearray] = []

    def inject(self, spec: FaultSpec) -> ActiveFault:
        params = {**DEFAULT_PARAMS[spec.type], **spec.params}
        fault = ActiveFault(
            type=spec.type, params=params, expires_at=self._clock() + spec.duration_s
        )
        self._faults[spec.type] = fault
        return fault

    def clear(self) -> None:
        self._faults.clear()
        self._leaked.clear()

    def active(self) -> list[ActiveFault]:
        now = self._clock()
        for fault_type in [t for t, f in self._faults.items() if f.expires_at <= now]:
            del self._faults[fault_type]
            if fault_type is FaultType.MEMORY_LEAK:
                self._leaked.clear()
        return list(self._faults.values())

    def _get(self, fault_type: FaultType) -> ActiveFault | None:
        return next((f for f in self.active() if f.type is fault_type), None)

    def _number(self, fault_type: FaultType, key: str) -> float:
        fault = self._get(fault_type)
        return float(fault.params[key]) if fault else 0.0

    def extra_latency_s(self) -> float:
        return self._number(FaultType.LATENCY, "ms") / 1000

    def should_fail(self) -> bool:
        rate = self._number(FaultType.ERROR_RATE, "rate")
        return rate > 0 and self._rng.random() < rate

    def leak_memory(self) -> int:
        """Allocate and keep memory for this request; return total leaked bytes."""
        megabytes = self._number(FaultType.MEMORY_LEAK, "mb_per_request")
        if megabytes > 0:
            self._leaked.append(bytearray(int(megabytes * 1024 * 1024)))
        return sum(len(chunk) for chunk in self._leaked)

    def config_override(self) -> tuple[str, str] | None:
        fault = self._get(FaultType.BAD_CONFIG)
        return (str(fault.params["key"]), str(fault.params["value"])) if fault else None

    def dependency_times_out(self, target: str) -> bool:
        fault = self._get(FaultType.DEPENDENCY_TIMEOUT)
        return fault is not None and str(fault.params["target"]) in {"*", target}

    def extra_query_s(self) -> float:
        return self._number(FaultType.SLOW_QUERY, "ms") / 1000

    def logs_quiet(self) -> bool:
        return self._get(FaultType.QUIET_LOGS) is not None

    def metrics_quiet(self) -> bool:
        return self._get(FaultType.QUIET_METRICS) is not None

    def noise_message(self) -> str | None:
        """The misleading error to log for this request, if log noise is on and it hits."""
        fault = self._get(FaultType.LOG_NOISE)
        if fault is None or self._rng.random() >= float(fault.params["rate"]):
            return None
        return str(fault.params["message"])
