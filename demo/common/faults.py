"""Fault injection for the demo services.

The demo exists to be broken on purpose. Faults are switched on over HTTP, expire on their own,
and leave only the evidence a real incident would leave (metrics, logs, errors). Nothing here
logs or exports which fault is active, so IncidentPilot has to find it from the evidence.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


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

    @model_validator(mode="after")
    def validate_params(self) -> Self:
        """Reject bad controls at injection time, before they can affect healthy requests."""
        defaults = DEFAULT_PARAMS[self.type]
        for key, value in self.params.items():
            if key not in defaults:
                raise ValueError(f"unknown parameter for {self.type}: {key}")
            if isinstance(defaults[key], float):
                number = float(value)
                if not math.isfinite(number) or number < 0:
                    raise ValueError(f"{key} must be finite and non-negative")
                if key == "rate" and number > 1:
                    raise ValueError("rate must be between 0 and 1")
                if key == "mb_per_request" and number > 256:
                    raise ValueError("one allocation cannot exceed the demo container's 256 MiB")
            elif key != "value" and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{key} must be non-empty text")
        return self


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
        self._leaked_bytes = 0

    def inject(self, spec: FaultSpec) -> ActiveFault:
        self._get(spec.type)  # expire any previous leak before replacing it
        params = {**DEFAULT_PARAMS[spec.type], **spec.params}
        fault = ActiveFault(
            type=spec.type, params=params, expires_at=self._clock() + spec.duration_s
        )
        self._faults[spec.type] = fault
        return fault

    def clear(self) -> None:
        self._faults.clear()
        self._free_memory()

    def _free_memory(self) -> None:
        self._leaked.clear()
        self._leaked_bytes = 0

    def active(self) -> list[ActiveFault]:
        now = self._clock()
        for kind in tuple(self._faults):
            self._lookup(kind, now)
        return list(self._faults.values())

    def _lookup(self, kind: FaultType, now: float) -> ActiveFault | None:
        fault = self._faults.get(kind)
        if fault and fault.expires_at <= now:
            del self._faults[kind]
            if kind is FaultType.MEMORY_LEAK:
                self._free_memory()
            return None
        return fault

    def _get(self, fault_type: FaultType) -> ActiveFault | None:
        return self._lookup(fault_type, self._clock())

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
        size = int(megabytes * 1024 * 1024)
        if size:
            self._leaked.append(bytearray(size))
            self._leaked_bytes += size
        return self._leaked_bytes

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
