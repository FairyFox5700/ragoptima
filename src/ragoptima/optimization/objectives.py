"""Objectives, normalization, constraints and the three optimization modes."""

from __future__ import annotations

import operator
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator


class Direction(StrEnum):
    MAXIMIZE = "maximize"
    MINIMIZE = "minimize"


class Objective(BaseModel):
    model_config = ConfigDict(frozen=True)

    metric: str
    direction: Direction
    lower: float  # metric value regarded as "worst possible"/"best possible" bound for scaling
    upper: float
    weight: PositiveFloat = 1.0

    @model_validator(mode="after")
    def _range(self) -> Objective:
        if self.upper <= self.lower:
            raise ValueError("upper must be greater than lower")
        return self

    @property
    def worst(self) -> float:
        return self.lower if self.direction == Direction.MAXIMIZE else self.upper

    def normalize(self, value: float | None) -> float:
        """Map to [0, 1] with 1 = best. Missing values are scored as the worst case."""
        if value is None:
            return 0.0
        x = (value - self.lower) / (self.upper - self.lower)
        x = min(1.0, max(0.0, x))
        return x if self.direction == Direction.MAXIMIZE else 1.0 - x


_OPS: dict[str, Callable[[float, float], bool]] = {
    "<=": operator.le, "<": operator.lt, ">=": operator.ge, ">": operator.gt,
}


class Constraint(BaseModel):
    model_config = ConfigDict(frozen=True)

    metric: str
    op: Literal["<=", "<", ">=", ">"]
    threshold: float

    def margin(self, value: float) -> float:
        """> 0 means violated (by that amount); <= 0 means satisfied."""
        if self.op in ("<=", "<"):
            return value - self.threshold
        return self.threshold - value

    def satisfied(self, value: float) -> bool:
        return _OPS[self.op](value, self.threshold)


class ConstraintResult(BaseModel):
    feasible: bool
    violations: list[str]
    margins: list[float]


class ObjectiveSet(BaseModel):
    model_config = ConfigDict(frozen=True)

    objectives: list[Objective] = Field(min_length=1)
    constraints: list[Constraint] = Field(default_factory=list)
    explanation: str = ""

    @model_validator(mode="after")
    def _unique(self) -> ObjectiveSet:
        names = [o.metric for o in self.objectives]
        if len(names) != len(set(names)):
            raise ValueError("duplicate objective metrics")
        return self

    @property
    def directions(self) -> list[Direction]:
        return [o.direction for o in self.objectives]

    @property
    def metrics(self) -> list[str]:
        return [o.metric for o in self.objectives]

    def vector(self, metrics: Mapping[str, float | None]) -> list[float]:
        out = []
        for o in self.objectives:
            v = metrics.get(o.metric)
            out.append(o.worst if v is None else float(v))
        return out

    def scalar_score(self, metrics: Mapping[str, float | None]) -> float:
        total_w = sum(o.weight for o in self.objectives)
        return sum(o.weight * o.normalize(metrics.get(o.metric)) for o in self.objectives) / total_w

    def check_constraints(self, metrics: Mapping[str, float | None]) -> ConstraintResult:
        violations: list[str] = []
        margins: list[float] = []
        for c in self.constraints:
            v = metrics.get(c.metric)
            if v is None:
                violations.append(f"{c.metric} unavailable (required {c.op} {c.threshold})")
                margins.append(float("inf"))
                continue
            m = c.margin(v)
            margins.append(m)
            if not c.satisfied(v):
                violations.append(f"{c.metric}={v:.4g} violates {c.op} {c.threshold}")
        return ConstraintResult(feasible=not violations, violations=violations, margins=margins)


def _obj(metric: str, direction: Direction, lo: float, hi: float, w: float = 1.0) -> Objective:
    return Objective(metric=metric, direction=direction, lower=lo, upper=hi, weight=w)


_MAX, _MIN = Direction.MAXIMIZE, Direction.MINIMIZE


def preset(name: str) -> ObjectiveSet:
    """The three optimization modes of the spec. Ranges/thresholds are illustrative defaults,
    not universal standards; override them per project."""
    if name == "quality_first":
        return ObjectiveSet(
            objectives=[
                _obj("answer_correctness", _MAX, 0, 1, 4), _obj("faithfulness", _MAX, 0.5, 1, 2),
                _obj("hallucination_rate", _MIN, 0, 0.5, 2),
                _obj("p95_latency_ms", _MIN, 500, 6000, 0.25),
                _obj("cost_per_query", _MIN, 0, 0.01, 0.25),
            ],
            explanation="Quality-first: scalar score = weighted mean of min-max-normalized "
            "objectives, with correctness, faithfulness and hallucination dominating; latency "
            "and cost only break ties.",
        )
    if name == "cost_efficiency":
        return ObjectiveSet(
            objectives=[
                _obj("answer_correctness", _MAX, 0, 1, 1.5),
                _obj("hallucination_rate", _MIN, 0, 0.5, 0.5),
                _obj("p95_latency_ms", _MIN, 500, 6000, 1.5),
                _obj("cost_per_query", _MIN, 0, 0.01, 3),
            ],
            constraints=[Constraint(metric="answer_correctness", op=">=", threshold=0.6)],
            explanation="Cost-efficiency: cost and latency carry most of the weight, guarded by "
            "a minimum answer-correctness constraint so cheap-but-useless configurations are "
            "rejected.",
        )
    if name == "balanced":
        return ObjectiveSet(
            objectives=[
                _obj("answer_correctness", _MAX, 0, 1, 2), _obj("faithfulness", _MAX, 0.5, 1, 1),
                _obj("hallucination_rate", _MIN, 0, 0.5, 1),
                _obj("p95_latency_ms", _MIN, 500, 6000, 1), _obj("cost_per_query", _MIN, 0, 0.01, 1),
            ],
            explanation="Balanced: quality metrics and efficiency metrics carry comparable "
            "weight (quality 4 : efficiency 2). For a true Pareto view use the multi-objective "
            "algorithm, which does not scalarize.",
        )
    raise ValueError(f"unknown preset {name!r}; expected quality_first, cost_efficiency or balanced")
