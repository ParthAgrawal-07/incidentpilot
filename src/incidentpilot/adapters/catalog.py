"""Load the service catalog (config/services.yaml) into the domain's ServiceCatalog."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from incidentpilot.domain.catalog import ServiceCatalog, ServiceInfo


class CatalogFileError(ValueError):
    """The catalog file is missing, is not YAML, or does not describe a valid catalog."""


def load_service_catalog(path: Path) -> ServiceCatalog:
    """Read a catalog file shaped ``services: {name: {description, depends_on, code_paths}}``."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        msg = f"cannot read service catalog {path}: {exc.strerror}"
        raise CatalogFileError(msg) from exc
    except yaml.YAMLError as exc:
        msg = f"service catalog {path} is not valid YAML: {exc}"
        raise CatalogFileError(msg) from exc
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict):
        msg = f"service catalog {path} must hold a 'services' mapping"
        raise CatalogFileError(msg)
    infos = []
    for name, fields in services.items():
        if fields is None:
            fields = {}
        if not isinstance(fields, dict):
            msg = f"service catalog {path}: service {name!r} must be a mapping"
            raise CatalogFileError(msg)
        try:
            infos.append(ServiceInfo(name=name, **fields))
        except (ValidationError, TypeError) as exc:
            msg = f"invalid service catalog {path}: {exc}"
            raise CatalogFileError(msg) from exc
    try:
        return ServiceCatalog(services=tuple(infos))
    except ValidationError as exc:
        msg = f"invalid service catalog {path}: {exc}"
        raise CatalogFileError(msg) from exc
