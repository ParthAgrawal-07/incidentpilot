"""The service catalog: which services exist, what each one calls, and where its code lives.

The planner uses it to decide which neighbours of an alerting service are worth checking.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

ServiceName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
"""Lower-case service name as it appears in alert labels, e.g. ``payments``."""


class UnknownServiceError(KeyError):
    """The catalog has no service by this name."""

    def __init__(self, service: str) -> None:
        super().__init__(service)
        self.service = service

    def __str__(self) -> str:
        return f"unknown service {self.service!r}"


class ServiceInfo(BaseModel):
    """One service: a short description, the services it calls, and its code paths."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: ServiceName
    description: str = ""
    depends_on: tuple[ServiceName, ...] = ()
    """Services this one calls directly (its upstreams)."""
    code_paths: tuple[str, ...] = ()
    """Repository paths that hold this service's code."""


class ServiceCatalog(BaseModel):
    """All known services. Build one with ``ServiceCatalog.of(...)``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    services: tuple[ServiceInfo, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        names: set[str] = set()
        for info in self.services:
            if info.name in names:
                msg = f"service {info.name!r} is listed more than once"
                raise ValueError(msg)
            names.add(info.name)
        for info in self.services:
            for dep in info.depends_on:
                if dep == info.name:
                    msg = f"service {info.name!r} depends on itself"
                    raise ValueError(msg)
                if dep not in names:
                    msg = f"service {info.name!r} depends on unknown service {dep!r}"
                    raise ValueError(msg)
        return self

    @classmethod
    def of(cls, *services: ServiceInfo) -> ServiceCatalog:
        return cls(services=services)

    @property
    def names(self) -> tuple[str, ...]:
        """Every service name, sorted."""
        return tuple(sorted(info.name for info in self.services))

    def __contains__(self, name: object) -> bool:
        return any(info.name == name for info in self.services)

    def get(self, name: str) -> ServiceInfo:
        """The service with this name, or raise UnknownServiceError."""
        for info in self.services:
            if info.name == name:
                return info
        raise UnknownServiceError(name)

    def dependencies(self, name: str) -> tuple[str, ...]:
        """Services ``name`` calls directly, sorted; empty for a service not in the catalog."""
        if name not in self:
            return ()
        return tuple(sorted(self.get(name).depends_on))
