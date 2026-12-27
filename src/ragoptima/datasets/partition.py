"""Deterministic, leakage-free automatic partitioning.

Cases are first collapsed into *units*: all cases with the same normalized question and all cases
sharing a ``group_key`` metadata value (e.g. the source document) form one unit that is never
split. Units are then stratified by category and spread over the partitions in proportion to the
requested ratios, ordered by a seeded hash so the same input always yields the same split.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence

from pydantic import BaseModel, Field, model_validator

from ragoptima.datasets.model import PARTITION_NAMES, TestCase, normalize_question


class PartitionRatios(BaseModel):
    train: float = Field(default=0.6, ge=0)
    validation: float = Field(default=0.15, ge=0)
    holdout: float = Field(default=0.25, ge=0)

    @model_validator(mode="after")
    def _sum(self) -> PartitionRatios:
        total = self.train + self.validation + self.holdout
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"partition ratios must sum to 1.0, got {total:.4f}")
        if self.train <= 0:
            raise ValueError("train ratio must be positive")
        return self

    def as_dict(self) -> dict[str, float]:
        return {"train": self.train, "validation": self.validation, "holdout": self.holdout}


class PartitionSpec(BaseModel):
    ratios: PartitionRatios = Field(default_factory=PartitionRatios)
    seed: int = 0
    group_key: str | None = None
    stratify_key: str | None = "category"


def _unit_keys(cases: Sequence[TestCase], group_key: str | None) -> dict[str, list[TestCase]]:
    """Union-find over (normalized question, group value) so linked cases share a unit."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for c in cases:
        node = f"case:{c.id}"
        find(node)
        union(node, f"q:{normalize_question(c.question)}")
        if group_key is not None and c.metadata.get(group_key) is not None:
            union(node, f"g:{c.metadata[group_key]}")
    units: dict[str, list[TestCase]] = defaultdict(list)
    for c in cases:
        units[find(f"case:{c.id}")].append(c)
    return units


def _h(seed: int, key: str) -> str:
    return hashlib.sha256(f"{seed}|{key}".encode()).hexdigest()


def auto_partition(cases: Sequence[TestCase], spec: PartitionSpec | None = None) -> dict[str, list[str]]:
    """Return ``{partition: [case ids]}`` covering every case exactly once."""
    spec = spec or PartitionSpec()
    ratios = spec.ratios.as_dict()
    active = [p for p in PARTITION_NAMES if ratios[p] > 0]
    units = _unit_keys(cases, spec.group_key)

    strata: dict[str, list[list[TestCase]]] = defaultdict(list)
    for members in units.values():
        first = sorted(members, key=lambda c: c.id)[0]
        s = str(first.metadata.get(spec.stratify_key, "")) if spec.stratify_key else ""
        strata[s].append(members)

    out: dict[str, list[str]] = {p: [] for p in PARTITION_NAMES}
    for stratum in sorted(strata):
        ordered = sorted(strata[stratum], key=lambda m: _h(spec.seed, min(c.id for c in m)))
        counts = dict.fromkeys(active, 0)
        total = 0
        for members in ordered:
            size = len(members)
            # choose the partition furthest below its target share after adding this unit
            best = max(active, key=lambda p: (ratios[p] * (total + size) - counts[p],
                                              ratios[p], -PARTITION_NAMES.index(p)))
            counts[best] += size
            total += size
            out[best].extend(c.id for c in members)

    # tiny datasets: make sure every requested partition gets at least one unit when possible
    unit_list = list(units.values())
    for p in active:
        if not out[p] and len(unit_list) >= len(active):
            donor = max(active, key=lambda q: len(out[q]))
            owner = {cid: part for part, ids in out.items() for cid in ids}
            movable = [m for m in unit_list if owner[m[0].id] == donor]
            if len(movable) > 1:
                m = sorted(movable, key=lambda mm: _h(spec.seed, min(c.id for c in mm)))[0]
                ids = {c.id for c in m}
                out[donor] = [i for i in out[donor] if i not in ids]
                out[p].extend(sorted(ids))
    order = {c.id: i for i, c in enumerate(cases)}
    return {p: sorted(ids, key=order.__getitem__) for p, ids in out.items() if ids}
