"""Aggregation of per-case evaluations into experiment-level metrics."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel

from ragoptima.evaluation import metrics as M
from ragoptima.evaluation.evaluators import CaseEvaluation

_RENAMED = {"latency_ms": "avg_latency_ms", "cost": "cost_per_query",
            "total_tokens": "avg_total_tokens", "input_tokens": "avg_input_tokens",
            "output_tokens": "avg_output_tokens"}


class AggregateResult(BaseModel):
    n_cases: int
    n_errors: int
    metrics: dict[str, float | None]
    sample_sizes: dict[str, int]


def aggregate(evals: Sequence[CaseEvaluation], successful_threshold: float = 0.5) -> AggregateResult:
    names: list[str] = []
    for e in evals:
        for k in e.metrics:
            if k not in names:
                names.append(k)
    out: dict[str, float | None] = {}
    sizes: dict[str, int] = {}
    for name in names:
        mean, n = M.mean_with_n(e.metrics.get(name) for e in evals)
        out[_RENAMED.get(name, name)] = mean
        sizes[_RENAMED.get(name, name)] = n

    lats = [v for e in evals if (v := e.metrics.get("latency_ms")) is not None]
    for q in (50, 95, 99):
        out[f"p{q}_latency_ms"] = M.percentile(lats, q)
        sizes[f"p{q}_latency_ms"] = len(lats)

    costs = [v for e in evals if (v := e.metrics.get("cost")) is not None]
    total_cost = sum(costs)
    successes = 0
    for e in evals:
        if e.error is not None:
            continue
        corr = e.metrics.get("answer_correctness")
        if corr is None or corr >= successful_threshold:
            successes += 1
    out["total_cost"] = total_cost if costs else None
    out["cost_per_successful_answer"] = total_cost / successes if costs and successes else None
    sizes["cost_per_successful_answer"] = successes
    return AggregateResult(
        n_cases=len(evals), n_errors=sum(1 for e in evals if e.error is not None),
        metrics=out, sample_sizes=sizes,
    )
