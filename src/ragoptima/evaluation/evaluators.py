"""Evaluator framework: independent, versioned evaluators behind a registry.

Every metric is labelled with a *kind* (spec section 8): ``measured`` (directly observed),
``estimated`` (derived from a configurable table), ``reference`` (compared with human-written
ground truth in the dataset), ``llm_judge`` or ``human``. This milestone ships only deterministic
``measured``/``estimated``/``reference`` evaluators; the LLM-judge and human-review slots are
documented extension points, not implemented.

Missing ground truth yields ``None`` (undefined) rather than an invented label.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from ragoptima.adapters.base import RAGResponse
from ragoptima.datasets.model import TestCase
from ragoptima.evaluation import metrics as M
from ragoptima.synthetic.text import content_tokens

MetricKind = Literal["measured", "estimated", "reference", "llm_judge", "human"]
MetricValues = dict[str, float | None]

CLAIM_SUPPORT_THRESHOLD = 0.85  # fraction of a claim's content tokens that the context contains
MATCH_THRESHOLD = 0.8  # token-F1 for "this answer sentence says the expected sentence"

_SENT = re.compile(r"(?<=[.!?])\s+")


def split_sentences(text: str) -> list[str]:
    return [" ".join(s.split()) for s in _SENT.split(text.strip()) if s.strip()]


def _f1(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    from collections import Counter

    ca, cb = Counter(a), Counter(b)
    overlap = sum((ca & cb).values())
    if overlap == 0:
        return 0.0
    p, r = overlap / len(a), overlap / len(b)
    return 2 * p * r / (p + r)


class PricingTable(BaseModel):
    """Configurable provider pricing. Never hard-coded as fact: the default is a clearly
    labelled illustrative table for the simulation."""

    label: str = "illustrative-simulation-pricing (not real provider prices)"
    currency: str = "EUR"
    llm_input_per_1k: float = 0.0005
    llm_output_per_1k: float = 0.0015
    embedding_per_1k: float = 0.0001
    rerank_per_1k_candidates: float = 0.002


@dataclass(frozen=True)
class EvalContext:
    case: TestCase
    response: RAGResponse
    k: int
    pricing: PricingTable

    @property
    def answerable(self) -> bool | None:
        flag = self.case.metadata.get("answerable")
        if flag is not None:
            return bool(flag)
        if self.case.expected_answer or self.case.expected_document_ids:
            return True
        return None

    @property
    def retrieved_doc_ids(self) -> list[str]:
        return [d.doc_id for d in self.response.retrieved_documents]

    @property
    def retrieved_texts(self) -> list[str]:
        return [d.text for d in self.response.retrieved_documents]


class EvaluatorOutput(BaseModel):
    metrics: MetricValues = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)


class Evaluator(ABC):
    evaluator_id: str
    evaluator_name: str
    description: str
    version: str = "1.0.0"
    supported_inputs: tuple[str, ...]
    result_schema: dict[str, str]  # metric name -> kind
    metric_kinds: dict[str, MetricKind]

    @abstractmethod
    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput: ...


class RetrievalEvaluator(Evaluator):
    evaluator_id = "retrieval"
    evaluator_name = "Retrieval evaluator"
    description = "Recall/Precision@K, MRR, NDCG, hit rate, context precision and recall."
    supported_inputs = ("expected_document_ids", "reference_contexts", "retrieved_documents")
    metric_kinds: dict[str, MetricKind] = {
        "recall@k": "reference", "precision@k": "reference", "mrr": "reference",
        "ndcg@k": "reference", "hit_rate@k": "reference", "context_precision": "reference",
        "context_recall": "reference",
    }
    result_schema = dict(metric_kinds)

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        rel = set(ctx.case.expected_document_ids)
        got = ctx.retrieved_doc_ids
        refs = ctx.case.reference_contexts
        texts = ctx.retrieved_texts
        return EvaluatorOutput(metrics={
            "recall@k": M.recall_at_k(got, rel, ctx.k),
            "precision@k": M.precision_at_k(got, rel, ctx.k),
            "mrr": M.reciprocal_rank(got, rel),
            "ndcg@k": M.ndcg_at_k(got, rel, ctx.k),
            "hit_rate@k": M.hit_rate(got, rel, ctx.k),
            "context_precision": M.context_precision_text(texts, refs),
            "context_recall": M.context_recall_text(texts, refs),
        })


class AnswerEvaluator(Evaluator):
    evaluator_id = "answer"
    evaluator_name = "Answer evaluator (reference-based)"
    description = ("Answer correctness (share of expected sentences conveyed), answer relevance "
                   "(share of answer sentences that are expected) and abstention accuracy. "
                   "Sentence matching by token-F1; not an LLM judge.")
    supported_inputs = ("expected_answer", "answerable", "response.answer", "response.abstained")
    metric_kinds: dict[str, MetricKind] = {
        "answer_correctness": "reference", "answer_relevance": "reference",
        "abstention_accuracy": "reference",
    }
    result_schema = dict(metric_kinds)

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        resp, case = ctx.response, ctx.case
        answerable = ctx.answerable
        out: MetricValues = {"answer_correctness": None, "answer_relevance": None,
                             "abstention_accuracy": None}
        if answerable is None:
            return EvaluatorOutput(metrics=out)
        out["abstention_accuracy"] = 1.0 if resp.abstained == (not answerable) else 0.0
        if not answerable:
            out["answer_correctness"] = 1.0 if resp.abstained else 0.0
            return EvaluatorOutput(metrics=out)
        if resp.abstained:
            out["answer_correctness"] = 0.0
            return EvaluatorOutput(metrics=out)
        if case.expected_answer:
            expected = [content_tokens(s) for s in split_sentences(case.expected_answer)]
            answer = [content_tokens(s) for s in split_sentences(resp.answer)]
            covered = sum(1 for e in expected if any(_f1(a, e) >= MATCH_THRESHOLD for a in answer))
            out["answer_correctness"] = covered / len(expected) if expected else None
            if answer:
                relevant = sum(1 for a in answer if any(_f1(a, e) >= MATCH_THRESHOLD for e in expected))
                out["answer_relevance"] = relevant / len(answer)
        return EvaluatorOutput(metrics=out)


class HallucinationEvaluator(Evaluator):
    evaluator_id = "hallucination"
    evaluator_name = "Claim-level faithfulness / hallucination evaluator"
    description = ("Splits the answer into claims (sentences) and checks each against the "
                   "retrieved context by content-token containment. Also flags citations to "
                   "documents that were never retrieved (fabricated references) and answers "
                   "given to unanswerable questions. Lexical heuristic, not an LLM judge: it "
                   "cannot detect paraphrased contradictions.")
    supported_inputs = ("response.answer", "response.retrieved_documents", "response.citations")
    metric_kinds: dict[str, MetricKind] = {"faithfulness": "estimated",
                                           "hallucination_rate": "estimated"}
    result_schema = dict(metric_kinds)

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        resp = ctx.response
        if resp.abstained:
            return EvaluatorOutput(metrics={"faithfulness": None, "hallucination_rate": 0.0},
                                   details={"claims": []})
        chunks = [(d.chunk_id, set(content_tokens(d.text))) for d in resp.retrieved_documents]
        claims = []
        for sentence in split_sentences(resp.answer):
            toks = content_tokens(sentence)
            if not toks:
                continue
            best, evidence = 0.0, []
            for cid, ctoks in chunks:
                frac = sum(1 for t in toks if t in ctoks) / len(toks)
                if frac > best + 1e-9:
                    best, evidence = frac, [cid]
                elif frac and abs(frac - best) <= 1e-9:
                    evidence.append(cid)
            supported = best >= CLAIM_SUPPORT_THRESHOLD
            claims.append({
                "claim": sentence,
                "support_status": "supported" if supported else "unsupported",
                "evidence": evidence if supported else [],
                "confidence": round(0.5 + 0.5 * (best if supported else 1 - best), 4),
            })
        fabricated_refs = sorted(set(resp.citations) - set(ctx.retrieved_doc_ids))
        n_unsupported = sum(1 for c in claims if c["support_status"] == "unsupported")
        faith = (len(claims) - n_unsupported) / len(claims) if claims else None
        halluc = n_unsupported > 0 or bool(fabricated_refs) or (ctx.answerable is False)
        return EvaluatorOutput(
            metrics={"faithfulness": faith, "hallucination_rate": 1.0 if halluc else 0.0},
            details={"claims": claims, "fabricated_citations": fabricated_refs},
        )


class CitationEvaluator(Evaluator):
    evaluator_id = "citation"
    evaluator_name = "Citation evaluator"
    description = ("Share of cited documents that exist in the retrieved set and, where ground "
                   "truth exists, are among the expected documents. Undefined with no citations.")
    supported_inputs = ("response.citations", "expected_citations", "expected_document_ids")
    metric_kinds: dict[str, MetricKind] = {"citation_accuracy": "reference"}
    result_schema = dict(metric_kinds)

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        cites = sorted(set(ctx.response.citations))
        if not cites:
            return EvaluatorOutput(metrics={"citation_accuracy": None})
        retrieved = set(ctx.retrieved_doc_ids)
        expected = set(ctx.case.expected_citations) | set(ctx.case.expected_document_ids)
        has_truth = bool(expected) or ctx.answerable is False
        ok = [c for c in cites if c in retrieved and (not has_truth or c in expected)]
        return EvaluatorOutput(metrics={"citation_accuracy": len(ok) / len(cites)},
                               details={"correct": ok, "cited": cites})


class CostEvaluator(Evaluator):
    evaluator_id = "cost"
    evaluator_name = "Cost evaluator"
    description = "Estimated cost per query from token usage and billable units x PricingTable."
    supported_inputs = ("response.token_usage", "response.metadata.billable", "pricing")
    metric_kinds: dict[str, MetricKind] = {
        "cost": "estimated", "input_tokens": "measured", "output_tokens": "measured",
        "total_tokens": "measured",
    }
    result_schema = dict(metric_kinds)

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        if ctx.response.metadata.get("token_usage_reported") is False:
            # The application did not report token usage: cost is *unknown*, not zero.
            return EvaluatorOutput(
                metrics={"cost": None, "input_tokens": None, "output_tokens": None,
                         "total_tokens": None},
                details={"reason": "token usage not reported by the application"})
        u, p = ctx.response.token_usage, ctx.pricing
        bill = ctx.response.metadata.get("billable", {}) or {}
        cost = (u.input / 1000 * p.llm_input_per_1k + u.output / 1000 * p.llm_output_per_1k
                + float(bill.get("embedding_tokens", 0.0)) / 1000 * p.embedding_per_1k
                + float(bill.get("rerank_candidates", 0.0)) / 1000 * p.rerank_per_1k_candidates)
        return EvaluatorOutput(metrics={
            "cost": cost, "input_tokens": float(u.input), "output_tokens": float(u.output),
            "total_tokens": float(u.total)})


class LatencyEvaluator(Evaluator):
    evaluator_id = "latency"
    evaluator_name = "Latency evaluator"
    description = "End-to-end latency as reported by the adapter, with per-stage breakdown."
    supported_inputs = ("response.latency_ms", "response.latency_breakdown")
    metric_kinds: dict[str, MetricKind] = {"latency_ms": "measured"}
    result_schema = dict(metric_kinds)

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        return EvaluatorOutput(metrics={"latency_ms": ctx.response.latency_ms},
                               details={"breakdown": ctx.response.latency_breakdown})


class EvaluatorRegistry:
    def __init__(self) -> None:
        self._evals: dict[str, Evaluator] = {}

    def register(self, ev: Evaluator) -> None:
        if ev.evaluator_id in self._evals:
            raise ValueError(f"evaluator {ev.evaluator_id!r} already registered")
        self._evals[ev.evaluator_id] = ev

    def get(self, evaluator_id: str) -> Evaluator:
        return self._evals[evaluator_id]

    def list(self) -> list[Evaluator]:
        return list(self._evals.values())


def default_evaluators() -> EvaluatorRegistry:
    reg = EvaluatorRegistry()
    for ev in (RetrievalEvaluator(), AnswerEvaluator(), HallucinationEvaluator(),
               CitationEvaluator(), CostEvaluator(), LatencyEvaluator()):
        reg.register(ev)
    return reg


class CaseEvaluation(BaseModel):
    case_id: str
    metrics: MetricValues
    details: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


def evaluate_case(
    case: TestCase,
    response: RAGResponse | None,
    evaluators: EvaluatorRegistry | Iterable[Evaluator],
    k: int,
    pricing: PricingTable,
    error: str | None = None,
) -> CaseEvaluation:
    if response is None:
        return CaseEvaluation(case_id=case.id, metrics={"error_rate": 1.0}, error=error or "error")
    ctx = EvalContext(case=case, response=response, k=k, pricing=pricing)
    evs = evaluators.list() if isinstance(evaluators, EvaluatorRegistry) else list(evaluators)
    metrics: MetricValues = {"error_rate": 0.0}
    details: dict[str, Any] = {}
    for ev in evs:
        out = ev.evaluate(ctx)
        metrics.update(out.metrics)
        if out.details:
            details[ev.evaluator_id] = out.details
    flat = dict(details.get("hallucination", {}))
    if "claims" in flat:
        details["claims"] = flat["claims"]
    return CaseEvaluation(case_id=case.id, metrics=metrics, details=details)


# --- metric documentation (definition / formula / inputs / aggregation / limitations) -----

METRIC_CATALOG: dict[str, dict[str, str]] = {
    "recall@k": {"definition": "Share of relevant documents found in the top K.",
                 "formula": "|relevant ∩ top-K| / |relevant|",
                 "inputs": "expected_document_ids", "aggregation": "mean over cases with labels",
                 "limitations": "binary relevance; deduplicated by document."},
    "precision@k": {"definition": "Share of the top-K documents that are relevant.",
                    "formula": "|relevant ∩ top-K| / min(K, retrieved)",
                    "inputs": "expected_document_ids", "aggregation": "mean over labelled cases",
                    "limitations": "denominator shrinks when fewer than K are retrieved."},
    "mrr": {"definition": "Reciprocal rank of the first relevant document.",
            "formula": "1 / rank_first_relevant", "inputs": "expected_document_ids",
            "aggregation": "mean", "limitations": "ignores further relevant documents."},
    "ndcg@k": {"definition": "Rank-discounted gain with binary relevance.",
               "formula": "DCG@K / IDCG@K, DCG = Σ rel_i / log2(i+1)",
               "inputs": "expected_document_ids", "aggregation": "mean",
               "limitations": "binary relevance only."},
    "hit_rate@k": {"definition": "1 if any relevant document is in the top K.",
                   "formula": "1[|relevant ∩ top-K| > 0]", "inputs": "expected_document_ids",
                   "aggregation": "mean", "limitations": "coarse."},
    "context_precision": {"definition": "Share of retrieved chunks containing a reference passage.",
                          "formula": "chunks with ≥1 reference_context / chunks retrieved",
                          "inputs": "reference_contexts", "aggregation": "mean",
                          "limitations": "requires verbatim reference passages."},
    "context_recall": {"definition": "Share of reference passages present in retrieved context.",
                       "formula": "found references / references", "inputs": "reference_contexts",
                       "aggregation": "mean", "limitations": "verbatim matching."},
    "answer_correctness": {"definition": "Share of expected sentences conveyed by the answer "
                           "(1/0 for abstention on unanswerable questions).",
                           "formula": "covered expected sentences / expected sentences",
                           "inputs": "expected_answer, answerable", "aggregation": "mean",
                           "limitations": "token-F1 sentence matching, not semantic; "
                                          "does not penalize extra content (see answer_relevance)."},
    "answer_relevance": {"definition": "Share of answer sentences that match expected content.",
                         "formula": "matching answer sentences / answer sentences",
                         "inputs": "expected_answer", "aggregation": "mean",
                         "limitations": "same as answer_correctness."},
    "faithfulness": {"definition": "Share of answer claims supported by retrieved context.",
                     "formula": "supported claims / claims", "inputs": "answer, retrieved text",
                     "aggregation": "mean over non-abstaining answers",
                     "limitations": "lexical containment; cannot detect subtle contradictions."},
    "hallucination_rate": {"definition": "Share of answers with ≥1 unsupported claim, a fabricated "
                           "citation, or an answer to an unanswerable question.",
                           "formula": "mean of per-answer binary flag", "inputs": "answer, context",
                           "aggregation": "mean", "limitations": "heuristic, see faithfulness."},
    "citation_accuracy": {"definition": "Share of cited documents that were retrieved and (when "
                          "ground truth exists) expected.",
                          "formula": "correct citations / citations", "inputs": "citations",
                          "aggregation": "mean over answers with citations",
                          "limitations": "does not check claim-level citation support."},
    "abstention_accuracy": {"definition": "Abstained iff the question is unanswerable.",
                            "formula": "1[abstained == not answerable]", "inputs": "answerable",
                            "aggregation": "mean", "limitations": "needs answerability labels."},
    "latency_ms": {"definition": "End-to-end latency; aggregated as mean, P50, P95, P99.",
                   "formula": "linear-interpolated percentiles", "inputs": "response.latency_ms",
                   "aggregation": "mean + percentiles over successful queries",
                   "limitations": "SIMULATED in the synthetic app."},
    "cost": {"definition": "Estimated cost per query from tokens and the pricing table.",
             "formula": "Σ units × price", "inputs": "token usage, billable units, pricing",
             "aggregation": "mean", "limitations": "estimate; pricing table is configurable."},
    "error_rate": {"definition": "Share of queries that failed.", "formula": "failed / total",
                   "inputs": "execution outcome", "aggregation": "mean", "limitations": ""},
}
