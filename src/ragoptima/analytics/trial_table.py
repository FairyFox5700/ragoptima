"""Trial table: the single, guarded entry point from persisted trials to analytics.

Rules enforced here (so every downstream analysis inherits them):

* **No holdout data.** A row whose ``partition`` is ``"holdout"`` raises
  :class:`HoldoutLeakageError`. Analytics are descriptive, post-hoc views of *train* trials; they
  never read holdout evaluations, and nothing computed from them is fed back to the optimizer.
* Only complete trials count; failed and partial trials are excluded (and counted).
* Duplicate configurations (same ``config_hash``; cached re-visits) count once - the search
  revisiting a configuration is not independent evidence.
* Conditional parameters (e.g. ``bm25_weight`` outside hybrid retrieval) are *inactive* in the
  rows where they do not apply, instead of looking like a real value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from ragoptima.analytics.comparison import PREFERRED_DIRECTION
from ragoptima.config.registry import ConfigurationRegistry

Kind = Literal["numeric", "categorical"]


class HoldoutLeakageError(ValueError):
    """Analytics were asked to consume holdout-partition data."""


@dataclass
class Column:
    pid: str
    kind: Kind
    values: list[Any]  # None where the parameter is inactive for that row


@dataclass
class TrialTable:
    target: str
    higher_is_better: bool
    trial_ids: list[int]
    configs: list[dict[str, Any]]
    norm_configs: list[dict[str, Any]]
    metrics: list[dict[str, float | None]]
    y: np.ndarray
    feasible: list[bool]
    columns: dict[str, Column]
    varied_params: list[str]
    constant_params: list[str]
    n_excluded: dict[str, int] = field(default_factory=dict)
    registry: ConfigurationRegistry | None = None

    @property
    def n(self) -> int:
        return len(self.trial_ids)

    def kind(self, pid: str) -> Kind:
        return self.columns[pid].kind

    def column(self, pid: str) -> Column:
        return self.columns[pid]

    def levels(self, pid: str) -> list[Any]:
        """Distinct active values: categorical in registry order, numeric ascending."""
        present = [v for v in self.columns[pid].values if v is not None]
        uniq = list(dict.fromkeys(present))
        if self.registry is not None:
            p = self.registry.get(pid)
            if p.type == "bool":
                return [v for v in (False, True) if v in uniq]
            if p.type == "categorical" and p.choices:
                return [c for c in p.choices if c in uniq]
        return sorted(uniq)

    def numeric(self, pid: str) -> np.ndarray:
        """Float values, NaN where inactive."""
        return np.array([np.nan if v is None else float(v) for v in self.columns[pid].values])

    def active_mask(self, pid: str) -> np.ndarray:
        return np.array([v is not None for v in self.columns[pid].values], dtype=bool)

    def codes(self, pid: str) -> np.ndarray:
        """Integer level code per row (-1 where inactive)."""
        lv = {v: i for i, v in enumerate(self.levels(pid))}
        return np.array([-1 if v is None else lv[v] for v in self.columns[pid].values], dtype=int)

    def metric_values(self, name: str) -> np.ndarray:
        return np.array([np.nan if m.get(name) is None else float(m[name]) for m in self.metrics])  # type: ignore[arg-type]

    def metric_names(self) -> list[str]:
        names: list[str] = []
        for m in self.metrics:
            for k in m:
                if k not in names:
                    names.append(k)
        return names


def build_trial_table(trials: Sequence[Mapping[str, Any]], registry: ConfigurationRegistry,
                      target: str = "score", params: Sequence[str] | None = None) -> TrialTable:
    for t in trials:
        if t.get("partition") == "holdout":
            raise HoldoutLeakageError(
                f"trial {t.get('number')} belongs to the holdout partition; analytics and "
                "recommendations are computed from train trials only and never from holdout data")
    excluded = {"not_complete": 0, "duplicate_config": 0, "missing_target": 0}
    if target != "score" and not any(target in (t.get("metrics") or {}) for t in trials):
        raise ValueError(f"unknown target {target!r}: no trial reports that metric")
    seen: set[str] = set()
    rows: list[Mapping[str, Any]] = []
    ys: list[float] = []
    for t in sorted(trials, key=lambda r: r["number"]):
        if t.get("state") != "complete":
            excluded["not_complete"] += 1
            continue
        h = t.get("config_hash") or repr(sorted(t["config"].items()))
        if t.get("cached") or h in seen:
            excluded["duplicate_config"] += 1
            continue
        v = t.get("score") if target == "score" else (t.get("metrics") or {}).get(target)
        if v is None:
            excluded["missing_target"] += 1
            continue
        seen.add(h)
        rows.append(t)
        ys.append(float(v))
    param_ids = list(params) if params is not None else [p.id for p in registry.parameters]
    columns: dict[str, Column] = {}
    varied: list[str] = []
    constant: list[str] = []
    norm = [registry.normalize(t["config"]) for t in rows]
    for pid in param_ids:
        p = registry.get(pid)
        vals: list[Any] = []
        for cfg in norm:
            vals.append(cfg.get(pid) if registry.is_active(pid, cfg) else None)
        kind: Kind = "numeric" if p.type in ("int", "float") else "categorical"
        columns[pid] = Column(pid, kind, vals)
        distinct = {v for v in vals if v is not None}
        (varied if len(distinct) >= 2 else constant).append(pid)
    higher = True if target == "score" else PREFERRED_DIRECTION.get(target, 1) > 0
    return TrialTable(
        target=target, higher_is_better=higher, trial_ids=[int(t["number"]) for t in rows],
        configs=[dict(t["config"]) for t in rows], norm_configs=norm,
        metrics=[dict(t.get("metrics") or {}) for t in rows],
        y=np.array(ys, dtype=float), feasible=[bool(t.get("feasible")) for t in rows],
        columns=columns, varied_params=varied, constant_params=constant, n_excluded=excluded,
        registry=registry)
