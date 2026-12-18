"""Typed model of benchmark/faults.yaml."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from demo.common.faults import FaultType

CATALOG_PATH = Path(__file__).with_name("faults.yaml")
"""The 10 hand-written base scenarios (IP-6)."""
BENCHMARK_PATH = Path(__file__).with_name("scenarios.yaml")
"""The 50+ scenario benchmark generated from the base ones (IP-19, ``make bench-generate``)."""
DemoService = Literal["gateway", "orders", "payments", "inventory"]
AlertName = Literal["ServiceDown", "HighErrorRate", "HighLatency", "MemoryGrowth"]


class Category(StrEnum):
    CODE_CHANGE = "code_change"
    CONFIG = "config"
    APPLICATION = "application"
    RESOURCE = "resource"
    DATABASE = "database"
    NETWORK = "network"
    AVAILABILITY = "availability"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FaultStep(_Strict):
    kind: Literal["fault"]
    service: DemoService
    type: FaultType
    params: dict[str, float | str] = Field(default_factory=dict)
    noise: bool = False
    """A mild background fault that is not the root cause (it must not fire an alert)."""


class CodeChangeStep(_Strict):
    kind: Literal["code_change"]
    service: DemoService
    patch: str
    commit_message: str = Field(min_length=1)


class StopServiceStep(_Strict):
    kind: Literal["stop_service"]
    service: DemoService


Step = Annotated[FaultStep | CodeChangeStep | StopServiceStep, Field(discriminator="kind")]


class ExpectedAlert(_Strict):
    alertname: AlertName
    service: DemoService


class RootCause(_Strict):
    service: DemoService
    acceptable_services: list[DemoService] = Field(default_factory=list)
    category: Category
    explanation: str = Field(min_length=20)
    expect_no_cause: bool = False
    """The evidence cannot show the cause, so the right answer is to name none (IP-31).
    ``service`` and ``category`` still say what was injected, for service accuracy."""

    def accepts(self, service: str) -> bool:
        return service == self.service or service in self.acceptable_services


class Scenario(_Strict):
    id: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    title: str
    injection: list[Step] = Field(min_length=1)
    expected_alert: ExpectedAlert
    root_cause: RootCause
    family: str | None = None
    """Template a generated scenario came from; None for a hand-written one."""
    warmup_s: float | None = Field(default=None, ge=0, le=600)
    """Traffic before the fault starts; None uses the runner's default."""


class Catalog(_Strict):
    version: Literal[1]
    scenarios: list[Scenario]

    @model_validator(mode="after")
    def _ids_are_unique(self) -> Catalog:
        ids = [s.id for s in self.scenarios]
        if len(ids) != len(set(ids)):
            msg = "scenario ids must be unique"
            raise ValueError(msg)
        return self

    def get(self, scenario_id: str) -> Scenario:
        for scenario in self.scenarios:
            if scenario.id == scenario_id:
                return scenario
        msg = f"unknown scenario {scenario_id!r}; known: {[s.id for s in self.scenarios]}"
        raise KeyError(msg)


def load_catalog(path: Path = CATALOG_PATH) -> Catalog:
    return Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_benchmark(path: Path = BENCHMARK_PATH) -> Catalog:
    """The generated benchmark set (``benchmark/scenarios.yaml``)."""
    return load_catalog(path)
