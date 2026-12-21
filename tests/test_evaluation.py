"""Slice 5: evaluators (known-example scoring), pricing, aggregation, evaluator registry."""

import pytest

from ragoptima.adapters.base import RAGResponse, RetrievedDocument, TokenUsage
from ragoptima.datasets.model import TestCase
from ragoptima.evaluation.aggregate import aggregate
from ragoptima.evaluation.evaluators import (
    CaseEvaluation,
    EvalContext,
    PricingTable,
    default_evaluators,
    evaluate_case,
)

S1 = "Termination requires 30 days written notice."
S2 = "Late payment accrues interest at 5 percent per month."


def _resp(answer, docs, citations=None, abstained=False, latency=100.0, tin=1000, tout=100,
          billable=None) -> RAGResponse:
    return RAGResponse(
        answer=answer, abstained=abstained,
        retrieved_documents=[RetrievedDocument(doc_id=d, chunk_id=f"{d}#c0", text=t, score=1.0)
                             for d, t in docs],
        citations=citations if citations is not None else [d for d, _ in docs],
        latency_ms=latency, token_usage=TokenUsage(input=tin, output=tout),
        metadata={"billable": billable or {}},
    )


CASE = TestCase(id="c1", question="q?", expected_answer=f"{S1} {S2}",
                expected_document_ids=["d1", "d2"], reference_contexts=[S1, S2],
                expected_citations=["d1", "d2"], metadata={"answerable": True})
UNANS = TestCase(id="u1", question="q?", metadata={"answerable": False})
PRICE = PricingTable(llm_input_per_1k=1.0, llm_output_per_1k=2.0, embedding_per_1k=0.0,
                     rerank_per_1k_candidates=0.0, currency="EUR", label="test")


def ev(case, resp, k=5):
    return evaluate_case(case, resp, default_evaluators(), k=k, pricing=PRICE)


def test_perfect_response_scores_perfectly():
    r = _resp(f"{S1} {S2}", [("d1", S1), ("d2", S2)])
    m = ev(CASE, r).metrics
    assert m["recall@k"] == 1.0 and m["precision@k"] == 1.0 and m["mrr"] == 1.0
    assert m["ndcg@k"] == pytest.approx(1.0) and m["hit_rate@k"] == 1.0
    assert m["context_precision"] == 1.0 and m["context_recall"] == 1.0
    assert m["answer_correctness"] == 1.0 and m["faithfulness"] == 1.0
    assert m["hallucination_rate"] == 0.0 and m["citation_accuracy"] == 1.0
    assert m["abstention_accuracy"] == 1.0 and m["error_rate"] == 0.0


def test_missing_half_of_expected_content_halves_correctness_and_recall():
    r = _resp(S1, [("d1", S1)])
    m = ev(CASE, r).metrics
    assert m["answer_correctness"] == pytest.approx(0.5)
    assert m["recall@k"] == pytest.approx(0.5)
    assert m["context_recall"] == pytest.approx(0.5)


def test_unsupported_claim_is_flagged_as_hallucination_with_claim_level_detail():
    fabricated = "The agreement expires after 77 days."
    r = _resp(f"{S1} {fabricated}", [("d1", S1)])
    result = ev(CASE, r)
    assert result.metrics["hallucination_rate"] == 1.0
    assert result.metrics["faithfulness"] == pytest.approx(0.5)
    claims = {c["claim"]: c for c in result.details["claims"]}
    assert claims[S1]["support_status"] == "supported"
    assert claims[fabricated]["support_status"] == "unsupported"
    assert claims[fabricated]["evidence"] == []
    assert 0 <= claims[fabricated]["confidence"] <= 1


def test_citations_to_wrong_or_unretrieved_documents_lower_citation_accuracy():
    r = _resp(f"{S1}", [("d1", S1)], citations=["d1", "d9"])
    assert ev(CASE, r).metrics["citation_accuracy"] == pytest.approx(0.5)


def test_no_citations_means_metric_is_undefined_not_perfect():
    r = _resp(S1, [("d1", S1)], citations=[])
    assert ev(CASE, r).metrics["citation_accuracy"] is None


def test_abstention_accuracy_and_correctness_on_unanswerable_questions():
    abst = _resp("The provided context does not contain enough information.", [], citations=[],
                 abstained=True)
    m = ev(UNANS, abst).metrics
    assert m["abstention_accuracy"] == 1.0 and m["answer_correctness"] == 1.0
    assert m["recall@k"] is None  # no relevance labels -> not invented
    bad = _resp("The deadline is 77 days.", [("d1", S1)], citations=["d1"])
    m = ev(UNANS, bad).metrics
    assert m["abstention_accuracy"] == 0.0 and m["answer_correctness"] == 0.0
    assert m["hallucination_rate"] == 1.0


def test_abstaining_on_answerable_question_is_wrong_but_not_a_hallucination():
    abst = _resp("I do not know.", [("d1", S1)], citations=[], abstained=True)
    m = ev(CASE, abst).metrics
    assert m["abstention_accuracy"] == 0.0
    assert m["answer_correctness"] == 0.0
    assert m["hallucination_rate"] == 0.0
    assert m["faithfulness"] is None


def test_retrieval_metrics_undefined_without_document_ground_truth():
    case = TestCase(id="n", question="q?", expected_answer=S1, reference_contexts=[S1],
                    metadata={"answerable": True})
    m = ev(case, _resp(S1, [("d1", S1)])).metrics
    assert m["recall@k"] is None and m["mrr"] is None
    assert m["answer_correctness"] == 1.0  # reference answer exists


def test_cost_uses_configurable_pricing_and_latency_is_passed_through():
    r = _resp(S1, [("d1", S1)], latency=250.0, tin=2000, tout=500)
    m = ev(CASE, r).metrics
    assert m["cost"] == pytest.approx(2000 / 1000 * 1.0 + 500 / 1000 * 2.0)
    assert m["latency_ms"] == 250.0 and m["total_tokens"] == 2500


def test_cost_includes_rerank_and_embedding_billables():
    price = PricingTable(llm_input_per_1k=0, llm_output_per_1k=0, embedding_per_1k=0.5,
                         rerank_per_1k_candidates=2.0, currency="EUR", label="t")
    r = _resp(S1, [("d1", S1)], billable={"embedding_tokens": 2000, "rerank_candidates": 500})
    m = evaluate_case(CASE, r, default_evaluators(), k=5, pricing=price).metrics
    assert m["cost"] == pytest.approx(1.0 + 1.0)


def test_failed_query_is_an_error_with_no_quality_scores():
    result = evaluate_case(CASE, None, default_evaluators(), k=5, pricing=PRICE,
                           error="timeout")
    assert result.metrics["error_rate"] == 1.0
    assert result.error == "timeout"
    assert result.metrics.get("answer_correctness") is None


def test_every_evaluator_declares_metadata():
    evs = default_evaluators()
    assert {e.evaluator_id for e in evs.list()} >= {
        "retrieval", "answer", "hallucination", "citation", "cost", "latency"}
    for e in evs.list():
        assert e.evaluator_name and e.description and e.supported_inputs and e.version
        assert isinstance(e.result_schema, dict) and e.result_schema


def test_aggregate_means_percentiles_and_sample_sizes():
    evals = []
    for i, lat in enumerate([100.0, 200.0, 300.0, 400.0]):
        r = _resp(f"{S1} {S2}" if i < 2 else S1, [("d1", S1), ("d2", S2)], latency=lat)
        evals.append(ev(CASE, r))
    evals.append(ev(UNANS, _resp("n/a", [], citations=[], abstained=True)))
    agg = aggregate(evals, successful_threshold=0.5)
    assert agg.n_cases == 5
    assert agg.metrics["answer_correctness"] == pytest.approx((1 + 1 + .5 + .5 + 1) / 5)
    assert agg.sample_sizes["recall@k"] == 4  # unanswerable excluded, not counted as 0
    assert agg.metrics["p50_latency_ms"] == pytest.approx(200.0 + 0.0, abs=60)
    assert agg.metrics["p95_latency_ms"] <= 400.0
    assert agg.metrics["error_rate"] == 0.0
    assert agg.metrics["cost_per_query"] > 0
    assert agg.metrics["cost_per_successful_answer"] >= agg.metrics["cost_per_query"]


def test_aggregate_error_rate_counts_failed_queries():
    good = ev(CASE, _resp(S1, [("d1", S1)]))
    bad = evaluate_case(CASE, None, default_evaluators(), k=5, pricing=PRICE, error="boom")
    agg = aggregate([good, bad])
    assert agg.metrics["error_rate"] == pytest.approx(0.5)
    assert agg.sample_sizes["answer_correctness"] == 1  # failed query has no quality score


def test_case_evaluation_is_serialisable():
    r = ev(CASE, _resp(S1, [("d1", S1)]))
    assert isinstance(r, CaseEvaluation)
    assert CaseEvaluation.model_validate_json(r.model_dump_json()).case_id == "c1"


def test_context_ctx_dataclass_available():
    assert EvalContext is not None
