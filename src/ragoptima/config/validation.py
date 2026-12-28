"""Capability- and dependency-aware validation of a configuration (spec section 6)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field

from ragoptima.adapters.base import Capabilities
from ragoptima.config.registry import ConfigurationRegistry


class ConfigValidationReport(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    normalized: dict[str, Any] = Field(default_factory=dict)
    inactive_parameters: list[str] = Field(default_factory=list)
    unsupported_parameters: list[str] = Field(default_factory=list)
    infrastructure_parameters: list[str] = Field(default_factory=list)
    requires_reindex: bool = False
    reindex_parameters: list[str] = Field(default_factory=list)
    changed_parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)


def validate_configuration(
    registry: ConfigurationRegistry,
    values: Mapping[str, Any],
    capabilities: Capabilities | None = None,
    baseline: Mapping[str, Any] | None = None,
    scope: ConfigurationRegistry | None = None,
) -> ConfigValidationReport:
    """Validate ``values`` (a partial or full configuration) against ``registry`` and, when
    given, the connected application's declared ``capabilities``. ``baseline`` defaults to the
    registry defaults and is what re-index/changed-parameter detection compares against.
    ``scope`` (e.g. an application's own registry) is used for normalization, re-index and change
    detection once the values are valid, so only parameters the application owns are reported."""
    errors: list[str] = []
    warnings: list[str] = []
    unsupported: list[str] = []
    infra: list[str] = []

    if capabilities is not None:
        supported = set(capabilities.supported_parameters)
        for key in values:
            if key in capabilities.requires_infrastructure_change:
                infra.append(key)
                errors.append(f"{key}: changing it requires an infrastructure change and cannot "
                              "be applied through this integration")
            elif key in capabilities.unsupported_parameters:
                unsupported.append(key)
                why = capabilities.unsupported_reasons.get(key)
                errors.append(f"{key}: not supported by the connected application"
                              + (f" ({why})" if why else ""))
            elif key not in supported and key in {p.id for p in registry.parameters}:
                unsupported.append(key)
                errors.append(f"{key}: not declared as supported by the connected application")

    res = registry.validate(values)
    for e in res.errors:
        if e not in errors:
            errors.append(e)

    registry = scope or registry
    base_values = {**registry.defaults(), **(dict(baseline) if baseline else {})}
    normalized: dict[str, Any] = {}
    inactive: list[str] = []
    reindex_params: list[str] = []
    changed: dict[str, dict[str, Any]] = {}
    if res.valid and not errors:
        scoped = registry.validate(values)
        if not scoped.valid:
            errors.extend(e for e in scoped.errors if e not in errors)
    if res.valid and not errors:
        normalized = dict(registry.normalize(values))
        merged = {**registry.defaults(), **values}
        for pid in (p.id for p in registry.parameters):
            if pid in values and not registry.is_active(pid, merged):
                inactive.append(pid)
                p = registry.get(pid)
                needs = ", ".join(f"{d}={'/'.join(map(str, v))}" for d, v in p.depends_on.items())
                warnings.append(f"{pid} is inactive unless {needs}; it was reset to its default "
                                f"{p.default!r}")
        base_norm = registry.normalize(base_values)
        for pid, new in normalized.items():
            old = base_norm.get(pid)
            if old != new:
                changed[pid] = {"from": old, "to": new}
                if registry.has(pid) and registry.get(pid).requires_reindex:
                    reindex_params.append(pid)
        if reindex_params:
            warnings.append("changing " + ", ".join(reindex_params)
                            + " requires re-indexing the knowledge base")
    return ConfigValidationReport(
        valid=not errors, errors=errors, warnings=warnings, normalized=normalized,
        inactive_parameters=inactive, unsupported_parameters=unsupported,
        infrastructure_parameters=infra, requires_reindex=bool(reindex_params),
        reindex_parameters=reindex_params, changed_parameters=changed,
    )
