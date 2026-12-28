"""Static analysis of a search space: capability, dependency, re-index and size checks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field

from ragoptima.adapters.base import Capabilities
from ragoptima.config.registry import ConfigurationRegistry
from ragoptima.optimization.search_space import SearchSpace


class ParameterSummary(BaseModel):
    id: str
    type: str
    low: float | None = None
    high: float | None = None
    step: float | None = None
    choices: list[Any] | None = None
    requires_reindex: bool = False
    depends_on: dict[str, list[Any]] = Field(default_factory=dict)


class SearchSpaceAnalysis(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    dimensions: int = 0
    reindex_parameters: list[str] = Field(default_factory=list)
    estimated_grid_size: int | None = None
    grid_note: str | None = None
    parameters: list[ParameterSummary] = Field(default_factory=list)


def analyze_search_space(
    space: SearchSpace,
    registry: ConfigurationRegistry,
    capabilities: Capabilities | None = None,
    base: Mapping[str, Any] | None = None,
) -> SearchSpaceAnalysis:
    """Validate ``space`` and explain its consequences *before* any experiment is paid for."""
    known = {p.id for p in registry.parameters}
    errors: list[str] = []
    warnings: list[str] = []
    cap_blocked: set[str] = set()

    if capabilities is not None:
        for pid in space.parameters:
            if pid not in known:
                continue
            if pid in capabilities.requires_infrastructure_change:
                cap_blocked.add(pid)
                errors.append(f"{pid}: changing it requires an infrastructure change; it cannot "
                              "be optimized through this integration")
            elif pid in capabilities.unsupported_parameters or \
                    pid not in capabilities.supported_parameters:
                cap_blocked.add(pid)
                why = capabilities.unsupported_reasons.get(pid)
                errors.append(f"{pid}: not supported by the connected application "
                              "(cannot be optimized through this integration)"
                              + (f": {why}" if why else ""))
    scoped = SearchSpace(parameters={k: v for k, v in space.parameters.items()
                                     if k not in cap_blocked}, grid_points=space.grid_points,
                         max_grid_size=space.max_grid_size)
    if cap_blocked and not scoped.parameters:
        inner = []
    else:
        inner = scoped.validate(registry)
    errors.extend(e for e in inner if e not in errors)

    base_values = registry.normalize({**registry.defaults(), **(dict(base) if base else {})})
    reindex = [pid for pid in space.parameters if pid in known and registry.get(pid).requires_reindex]
    if reindex:
        warnings.append("re-index required when these change: " + ", ".join(reindex)
                        + " - every distinct value rebuilds the index, which makes trials "
                        "slower and more expensive")

    summaries: list[ParameterSummary] = []
    if not errors:
        for pid in space.parameters:
            p = registry.get(pid)
            d = space.domain(registry, pid)
            n_values = len(d.grid_values()) if d.choices is not None or d.low is not None else 0
            if n_values == 1:
                warnings.append(f"{pid}: the search domain holds a single value; it is constant "
                                "and adds no search dimension")
            for dep, allowed in p.depends_on.items():
                if dep in space.parameters:
                    continue
                if base_values.get(dep) not in allowed:
                    warnings.append(
                        f"{pid} can never be active: it needs {dep} in {list(allowed)} but "
                        f"{dep} is not searched and its base value is {base_values.get(dep)!r}")
            summaries.append(ParameterSummary(
                id=pid, type=p.type, low=d.low, high=d.high, step=d.step,
                choices=list(d.choices) if d.choices is not None else None,
                requires_reindex=p.requires_reindex,
                depends_on={k: list(v) for k, v in p.depends_on.items()}))

    grid: int | None = None
    note: str | None = None
    if not errors and space.parameters:
        try:
            grid = space.estimate_grid_size(registry, base_values)
            if grid > space.max_grid_size:
                note = (f"grid has {grid} configurations, above max_grid_size="
                        f"{space.max_grid_size}; use random/TPE/NSGA-II")
        except ValueError as e:
            note = str(e)
    return SearchSpaceAnalysis(
        valid=not errors, errors=errors, warnings=warnings, dimensions=len(space.parameters),
        reindex_parameters=reindex, estimated_grid_size=grid, grid_note=note,
        parameters=summaries,
    )
