"""Search-space definition on top of the configuration registry."""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ragoptima.config.registry import ConfigurationRegistry, ParameterDefinition


class ParamRange(BaseModel):
    """Optional narrowing of a registry parameter's range (or explicit candidate values)."""

    model_config = ConfigDict(frozen=True)

    minimum: float | None = None
    maximum: float | None = None
    choices: list[Any] | None = None


@dataclass(frozen=True)
class Domain:
    """Resolved sampling domain of one parameter."""

    param: ParameterDefinition
    kind: str  # int | float | categorical
    low: float | None
    high: float | None
    step: float | None
    choices: tuple[Any, ...] | None
    grid_points: int

    def grid_values(self) -> list[Any]:
        if self.choices is not None:
            return list(self.choices)
        assert self.low is not None and self.high is not None
        if self.step:
            n = int(math.floor((self.high - self.low) / self.step + 1e-9)) + 1
            all_vals = [self.low + i * self.step for i in range(n)]
        else:
            all_vals = [self.low + i * (self.high - self.low) / max(1, self.grid_points - 1)
                        for i in range(self.grid_points)]
        if len(all_vals) > self.grid_points:
            idx = sorted({round(i * (len(all_vals) - 1) / (self.grid_points - 1))
                          for i in range(self.grid_points)}) if self.grid_points > 1 else [0]
            all_vals = [all_vals[i] for i in idx]
        if self.kind == "int":
            return [int(round(v)) for v in all_vals]
        return [round(v, 10) for v in all_vals]


class SearchSpace(BaseModel):
    parameters: dict[str, ParamRange | None]
    grid_points: int = Field(default=3, ge=2)
    max_grid_size: int = Field(default=500, ge=1)

    def validate(  # type: ignore[override]
        self, registry: ConfigurationRegistry, supported: set[str] | None = None
    ) -> list[str]:
        errors: list[str] = []
        if not self.parameters:
            errors.append("search space is empty")
        for pid, rng in self.parameters.items():
            try:
                p = registry.get(pid)
            except KeyError:
                errors.append(f"{pid}: unknown parameter")
                continue
            if supported is not None and pid not in supported:
                errors.append(f"{pid}: not supported by the connected application "
                              "(cannot be optimized through this integration)")
                continue
            if not p.tunable:
                errors.append(f"{pid}: parameter is not tunable")
            if rng is None:
                continue
            if rng.choices is not None:
                if not rng.choices:
                    errors.append(f"{pid}: choices must not be empty")
                if len({repr(c) for c in rng.choices}) != len(rng.choices):
                    errors.append(f"{pid}: duplicate values in choices")
                for c in rng.choices:
                    err = p.check_value(c)
                    if err:
                        errors.append(err)
            if rng.minimum is not None or rng.maximum is not None:
                if p.type not in ("int", "float"):
                    errors.append(f"{pid}: numeric range given for non-numeric parameter")
                    continue
                lo = rng.minimum if rng.minimum is not None else p.minimum
                hi = rng.maximum if rng.maximum is not None else p.maximum
                assert lo is not None and hi is not None
                if lo > hi:
                    errors.append(f"{pid}: minimum {lo} greater than maximum {hi}")
                assert p.minimum is not None and p.maximum is not None
                if lo < p.minimum or hi > p.maximum:
                    errors.append(f"{pid}: range [{lo}, {hi}] outside allowed "
                                  f"[{p.minimum}, {p.maximum}]")
                elif lo <= hi and p.step:
                    snapped = self.domain(registry, pid)
                    if snapped.low is not None and snapped.high is not None \
                            and snapped.low > snapped.high:
                        errors.append(f"{pid}: range [{lo}, {hi}] contains no valid value on the "
                                      f"step grid ({p.minimum} + k*{p.step})")
        return errors

    def domain(self, registry: ConfigurationRegistry, pid: str) -> Domain:
        p = registry.get(pid)
        rng = self.parameters.get(pid)
        if p.type == "bool":
            return Domain(p, "categorical", None, None, None, (False, True), self.grid_points)
        choices: tuple[Any, ...] | None = None
        if rng is not None and rng.choices is not None:
            choices = tuple(rng.choices)
        elif p.type == "categorical":
            choices = tuple(p.choices or ())
        if choices is not None:
            return Domain(p, "categorical", None, None, None, choices, self.grid_points)
        lo = rng.minimum if rng and rng.minimum is not None else p.minimum
        hi = rng.maximum if rng and rng.maximum is not None else p.maximum
        if p.step and lo is not None and hi is not None and p.minimum is not None:
            # snap bounds inward onto the registry's step grid
            lo = round(p.minimum + math.ceil((lo - p.minimum) / p.step - 1e-9) * p.step, 10)
            hi = round(p.minimum + math.floor((hi - p.minimum) / p.step + 1e-9) * p.step, 10)
        return Domain(p, p.type, lo, hi, p.step, None, self.grid_points)

    def ordered_parameters(self, registry: ConfigurationRegistry) -> list[str]:
        """Topological order: controlling parameters before the ones that depend on them."""
        remaining = list(self.parameters)
        ordered: list[str] = []
        while remaining:
            progressed = False
            for pid in list(remaining):
                deps = [d for d in registry.get(pid).depends_on if d in remaining]
                if not deps:
                    ordered.append(pid)
                    remaining.remove(pid)
                    progressed = True
            if not progressed:  # cyclic dependency; registry forbids it in practice
                ordered.extend(remaining)
                break
        return ordered

    def _grid_configs(self, registry: ConfigurationRegistry, base: Mapping[str, Any]) -> list[dict[str, Any]]:
        names = self.ordered_parameters(registry)
        domains = [self.domain(registry, n).grid_values() for n in names]
        raw = 1
        for d in domains:
            raw *= max(1, len(d))
        if raw > 50 * self.max_grid_size:
            raise ValueError(f"grid has {raw} raw combinations, far above max_grid_size="
                             f"{self.max_grid_size}; reduce parameters/grid_points or use "
                             "random/TPE search")
        seen: set[tuple[tuple[str, Any], ...]] = set()
        out: list[dict[str, Any]] = []
        for combo in itertools.product(*domains):
            cfg = registry.normalize({**base, **dict(zip(names, combo, strict=True))})
            if not registry.validate(cfg).valid:
                continue
            key = tuple(sorted(cfg.items()))
            if key in seen:
                continue
            seen.add(key)
            out.append(cfg)
        return out

    def estimate_grid_size(self, registry: ConfigurationRegistry, base: Mapping[str, Any]) -> int:
        return len(self._grid_configs(registry, base))

    def enumerate_grid(self, registry: ConfigurationRegistry, base: Mapping[str, Any]) -> list[dict[str, Any]]:
        configs = self._grid_configs(registry, base)
        if len(configs) > self.max_grid_size:
            raise ValueError(f"grid has {len(configs)} configurations, above max_grid_size="
                             f"{self.max_grid_size}")
        return configs
