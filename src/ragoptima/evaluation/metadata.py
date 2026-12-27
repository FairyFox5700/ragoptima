"""Evaluator and metric registry *metadata* for the API (no evaluation happens here).

Describes every evaluator - its version, the metrics it emits, the dataset labels it needs, whether
it is deterministic, and (for the opt-in RAGAS LLM judge) whether its optional extra is installed.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ragoptima.adapters.extensions.base import module_available
from ragoptima.evaluation.evaluators import (
    METRIC_CATALOG,
    Evaluator,
    EvaluatorRegistry,
    default_evaluators,
)
from ragoptima.evaluation.ragas_evaluator import RagasEvaluator

Direction = Literal["higher_is_better", "lower_is_better", "informational"]

LABEL_FIELDS = ("expected_document_ids", "reference_contexts", "expected_answer", "answerable")

# raw per-case metric name -> name used in aggregated results (see evaluation.aggregate)
AGGREGATED_NAMES: dict[str, list[str]] = {
    "latency_ms": ["avg_latency_ms", "p50_latency_ms", "p95_latency_ms", "p99_latency_ms"],
    "cost": ["cost_per_query", "total_cost", "cost_per_successful_answer"],
    "input_tokens": ["avg_input_tokens"], "output_tokens": ["avg_output_tokens"],
    "total_tokens": ["avg_total_tokens"],
}
LOWER_IS_BETTER = {"hallucination_rate", "latency_ms", "cost", "error_rate"}
INFORMATIONAL = {"input_tokens", "output_tokens", "total_tokens"}


def direction_of(metric: str) -> Direction:
    if metric in INFORMATIONAL:
        return "informational"
    return "lower_is_better" if metric in LOWER_IS_BETTER else "higher_is_better"


class MetricInfo(BaseModel):
    name: str
    kind: str
    direction: Direction
    aggregated_names: list[str] = Field(default_factory=list)
    definition: str = ""
    formula: str = ""
    inputs: str = ""
    aggregation: str = ""
    limitations: str = ""
    documented: bool = True


class EvaluatorInfo(BaseModel):
    id: str
    name: str
    version: str
    description: str
    deterministic: bool
    status: Literal["default", "optional"]
    available: bool
    unavailable_reason: str | None = None
    runnable_via_api: bool
    requires_labels: list[str]
    supported_inputs: list[str]
    metrics: list[MetricInfo]
    cost: Literal["none", "llm_calls"] = "none"
    notes: list[str] = Field(default_factory=list)


def _metric_info(name: str, kind: str) -> MetricInfo:
    cat = METRIC_CATALOG.get(name)
    return MetricInfo(
        name=name, kind=kind, direction=direction_of(name),
        aggregated_names=AGGREGATED_NAMES.get(name, [name]),
        documented=cat is not None,
        **({k: cat.get(k, "") for k in ("definition", "formula", "inputs", "aggregation",
                                       "limitations")} if cat else {}))


def _info(ev: Evaluator | type[RagasEvaluator], *, status: Literal["default", "optional"],
          available: bool, reason: str | None, runnable: bool, deterministic: bool,
          cost: Literal["none", "llm_calls"], notes: list[str]) -> EvaluatorInfo:
    inputs = list(ev.supported_inputs)
    label_text = " ".join(inputs)
    return EvaluatorInfo(
        id=ev.evaluator_id, name=ev.evaluator_name, version=ev.version, description=ev.description,
        deterministic=deterministic, status=status, available=available, unavailable_reason=reason,
        runnable_via_api=runnable, supported_inputs=inputs,
        requires_labels=[f for f in LABEL_FIELDS if f in label_text],
        metrics=[_metric_info(m, k) for m, k in ev.metric_kinds.items()], cost=cost, notes=notes)


def describe_evaluators(registry: EvaluatorRegistry | None = None) -> list[EvaluatorInfo]:
    reg = registry or default_evaluators()
    out = [_info(ev, status="default", available=True, reason=None, runnable=True,
                 deterministic=True, cost="none",
                 notes=["Missing ground truth yields an undefined metric, never an invented one."])
           for ev in reg.list()]
    have = module_available("ragas") and module_available("langchain_ollama")
    out.append(_info(
        RagasEvaluator, status="optional", available=have,
        reason=None if have else "optional extra not installed: pip install 'ragoptima[ragas]' "
                                 "(also needs a real LLM, e.g. a local Ollama model)",
        runnable=False, deterministic=False, cost="llm_calls",
        notes=["LLM judge: not reproducible run-to-run, slow and possibly costly; use only on a "
               "few finalist configurations. Not wired into the API baseline or search loop."]))
    return out


def describe_metrics(registry: EvaluatorRegistry | None = None) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for e in describe_evaluators(registry):
        for m in e.metrics:
            entry = seen.setdefault(m.name, {**m.model_dump(), "evaluators": []})
            entry["evaluators"].append(e.id)
    return list(seen.values())
