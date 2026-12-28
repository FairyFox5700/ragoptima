"""Unknown token usage must yield an undefined cost, never a fabricated zero."""

from __future__ import annotations

from ragoptima.adapters.base import RAGResponse, TokenUsage
from ragoptima.datasets.model import TestCase
from ragoptima.evaluation.aggregate import aggregate
from ragoptima.evaluation.evaluators import PricingTable, default_evaluators, evaluate_case


def _eval(meta: dict, usage: TokenUsage):
    case = TestCase(id="t", question="q q q")
    resp = RAGResponse(answer="a", latency_ms=10.0, token_usage=usage, metadata=meta)
    return evaluate_case(case, resp, default_evaluators(), k=5, pricing=PricingTable())


def test_cost_is_none_when_usage_is_declared_unreported():
    ev = _eval({"token_usage_reported": False}, TokenUsage())
    assert ev.metrics["cost"] is None and ev.metrics["total_tokens"] is None
    assert ev.details["cost"]["reason"].startswith("token usage not reported")
    agg = aggregate([ev, ev])
    assert agg.metrics["cost_per_query"] is None and agg.metrics["total_cost"] is None
    assert agg.sample_sizes["cost_per_query"] == 0


def test_cost_unchanged_when_usage_is_reported_or_flag_absent():
    reported = _eval({"token_usage_reported": True}, TokenUsage(input=1000, output=1000))
    assert reported.metrics["cost"] == 0.0005 + 0.0015
    legacy = _eval({}, TokenUsage(input=1000, output=0))  # synthetic adapter sets no flag
    assert legacy.metrics["cost"] == 0.0005 and legacy.metrics["input_tokens"] == 1000.0
