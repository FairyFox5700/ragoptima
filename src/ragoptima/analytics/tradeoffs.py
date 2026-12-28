"""Pareto frontier and deterministic trade-off explanations.

Computed post hoc from the sampled, feasible, complete train trials - whichever algorithm ran
(scalarizing TPE or Pareto NSGA-II). The front is only as good as the sampling: configurations that
were never tried cannot appear on it. Normalization bounds (used for the knee point) come from the
study's objective definition, i.e. they encode user preference, not nature.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, Field

from ragoptima.analytics.pareto import dominates, pareto_front
from ragoptima.analytics.trial_table import TrialTable
from ragoptima.optimization.objectives import ObjectiveSet


class FrontPoint(BaseModel):
    trial_id: int
    values: dict[str, float]
    score: float
    is_knee: bool = False
    extreme_for: list[str] = Field(default_factory=list)
    dominates_n: int = 0
    distance_to_ideal: float
    tied_trial_ids: list[int] = Field(default_factory=list)  # other trials with identical objectives


class Step(BaseModel):
    from_trial: int
    to_trial: int
    delta: dict[str, float]
    rate: float | None  # |change in first objective| per unit |change in second| (2 objectives)
    text: str


class DominatedExplanation(BaseModel):
    trial_id: int
    dominated_by: int
    better_on: list[str]
    text: str


class TradeoffReport(BaseModel):
    metrics: list[str]
    directions: list[str]
    n_candidates: int = 0
    n_excluded_infeasible: int = 0
    n_excluded_incomplete: int = 0
    n_dominated: int = 0
    insufficient_data: bool = False
    front: list[FrontPoint] = Field(default_factory=list)
    knee_trial_id: int | None = None
    extremes: dict[str, int] = Field(default_factory=dict)
    steps: list[Step] = Field(default_factory=list)
    dominated_explanations: dict[int, DominatedExplanation] = Field(default_factory=dict)
    explanation: str = ""
    warnings: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=lambda: [
        "The front is built from the sampled trials only; configurations that were never tried "
        "cannot appear on it, so the true trade-off curve may be better.",
        "The knee point depends on the objective bounds in the study definition (min-max "
        "normalization) - it encodes a preference, not a property of the system.",
        "Differences between front points are observed on the train partition and are not "
        "causal explanations; validate any choice on held-out data."])


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _fmt(v: float) -> str:
    return f"{v:.4g}"


def analyze_tradeoffs(table: TrialTable, objectives: ObjectiveSet, max_dominated: int = 25,
                      ) -> TradeoffReport:
    metrics, dirs = objectives.metrics, [d.value for d in objectives.directions]
    rep = TradeoffReport(metrics=metrics, directions=dirs)
    if len(metrics) < 2:
        rep.insufficient_data = True
        rep.warnings.append("A trade-off needs at least two objectives; this study has one.")
        return rep
    rows: list[int] = []
    for i, m in enumerate(table.metrics):
        if not table.feasible[i]:
            rep.n_excluded_infeasible += 1
        elif any(m.get(o.metric) is None for o in objectives.objectives):
            rep.n_excluded_incomplete += 1
        else:
            rows.append(i)
    rep.n_candidates = len(rows)
    if len(rows) < 2:
        rep.insufficient_data = True
        rep.warnings.append(f"Only {len(rows)} feasible trial(s) with all objective metrics; at "
                            "least 2 are needed to describe a trade-off.")
        return rep
    vecs = [objectives.vector(table.metrics[i]) for i in rows]
    front_idx = pareto_front(vecs, objectives.directions)
    all_front_rows = [rows[k] for k in front_idx]
    rep.n_dominated = len(rows) - len(all_front_rows)
    # identical objective vectors (different configs, same outcome) are one trade-off point
    by_vec: dict[tuple[float, ...], list[int]] = {}
    for i in sorted(all_front_rows, key=lambda r: table.trial_ids[r]):
        by_vec.setdefault(tuple(round(v, 12) for v in objectives.vector(table.metrics[i])),
                          []).append(i)
    front_rows = [grp[0] for grp in by_vec.values()]
    ties = {grp[0]: [table.trial_ids[r] for r in grp[1:]] for grp in by_vec.values()}

    def dist(i: int) -> float:
        return math.sqrt(sum((1.0 - o.normalize(table.metrics[i][o.metric])) ** 2
                             for o in objectives.objectives))

    def sort_key(i: int) -> tuple[float, int]:
        first = objectives.objectives[0]
        v = float(table.metrics[i][first.metric])  # type: ignore[arg-type]
        return (v if first.direction.value == "maximize" else -v, table.trial_ids[i])

    front_rows.sort(key=sort_key)
    knee = min(front_rows, key=lambda i: (dist(i), table.trial_ids[i]))
    for o in objectives.objectives:
        best = max(front_rows, key=lambda i, o=o: (  # type: ignore[misc]
            (1 if o.direction.value == "maximize" else -1) * float(table.metrics[i][o.metric]),  # type: ignore[arg-type]
            -table.trial_ids[i]))
        rep.extremes[o.metric] = table.trial_ids[best]
    row_vec = {i: objectives.vector(table.metrics[i]) for i in rows}
    for i in front_rows:
        tid = table.trial_ids[i]
        dom_n = sum(1 for j in rows if j != i
                    and dominates(row_vec[i], row_vec[j], objectives.directions))
        rep.front.append(FrontPoint(
            trial_id=tid, values={o.metric: float(table.metrics[i][o.metric])  # type: ignore[arg-type]
                                  for o in objectives.objectives},
            score=float(table.y[i]) if table.target == "score" else float("nan"),
            is_knee=i == knee, extreme_for=[m for m, t in rep.extremes.items() if t == tid],
            dominates_n=dom_n, distance_to_ideal=dist(i), tied_trial_ids=ties[i]))
    rep.knee_trial_id = table.trial_ids[knee]

    m0, m1 = metrics[0], metrics[1]
    if len(metrics) > 2:
        rep.warnings.append(
            f"{len(metrics)} objectives: step-by-step marginal trade-offs are given only for two "
            "objectives, and with this many objectives most trials tend to be non-dominated.")
    for a, b in zip(rep.front, rep.front[1:], strict=False) if len(metrics) == 2 else []:
        delta = {m: b.values[m] - a.values[m] for m in metrics}
        rate = abs(delta[m0]) / abs(delta[m1]) if abs(delta[m1]) > 1e-12 else None
        rep.steps.append(Step(
            from_trial=a.trial_id, to_trial=b.trial_id, delta=delta, rate=rate,
            text=(f"Moving from trial {a.trial_id} to trial {b.trial_id} along the front, {m0} "
                  f"changed by {delta[m0]:+.4g} ({_fmt(a.values[m0])} -> {_fmt(b.values[m0])}) "
                  f"while {m1} changed by {delta[m1]:+.4g} ({_fmt(a.values[m1])} -> "
                  f"{_fmt(b.values[m1])})" + (f", about {rate:.4g} {m0} per unit of {m1}."
                                              if rate is not None else "."))))
    front_set = set(front_rows)
    others = [i for i in rows if i not in front_set]
    others.sort(key=lambda i: (-float(table.y[i]), table.trial_ids[i]))
    for i in others[:max_dominated]:
        doms = [j for j in front_rows if dominates(row_vec[j], row_vec[i], objectives.directions)]
        if not doms:
            continue
        j = min(doms, key=lambda j: (dist(j), table.trial_ids[j]))
        better = [o.metric for o in objectives.objectives
                  if (table.metrics[j][o.metric] != table.metrics[i][o.metric])]
        tid, did = table.trial_ids[i], table.trial_ids[j]
        rep.dominated_explanations[tid] = DominatedExplanation(
            trial_id=tid, dominated_by=did, better_on=better,
            text=f"Trial {tid} is dominated by trial {did}: trial {did} is at least as good on "
                 f"every objective and strictly better on {', '.join(better)}.")

    names = "; ".join(f"best {m}: trial {t}" for m, t in rep.extremes.items())
    if len(rep.front) == 1:
        rep.explanation = (f"No trade-off in the sampled trials: trial {rep.front[0].trial_id} is "
                           f"at least as good as every other feasible trial on all {len(metrics)} "
                           "objectives.")
    else:
        rep.explanation = (
            f"There is a trade-off among {_join(metrics)} in the sampled trials: "
            f"{len(all_front_rows)} of {len(rows)} feasible trials are non-dominated, forming "
            f"{len(rep.front)} distinct trade-off points ({names}). "
            f"Trial {rep.knee_trial_id} lies closest to the ideal point in normalized objective "
            "space (the 'knee'): the most balanced choice under the study's objective bounds.")
    if table.target != "score":
        rep.warnings.append("Scores are shown only when the table target is the scalar score.")
    return rep
