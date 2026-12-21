"""Characterization tests of the simulated landscape (spec section 23). These were written AFTER
the pipeline (not red-first) to pin its known trade-offs so optimizer tests stay meaningful.
"""

import pytest

from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.evaluation.aggregate import aggregate
from ragoptima.evaluation.evaluators import PricingTable, default_evaluators, evaluate_case
from ragoptima.synthetic.corpus import build_world

EVS = default_evaluators()
PRICE = PricingTable()


@pytest.fixture(scope="module")
def world():
    return build_world(seed=7)


@pytest.fixture(scope="module")
def run(world):
    adapter = SyntheticRAGAdapter(world)
    adapter.connect()
    cmap = world.dataset.case_map()
    cases = [cmap[i] for i in world.dataset.partitions["train"]]
    cache: dict[tuple, dict] = {}

    def _run(types=None, **cfg):
        key = (tuple(sorted(cfg.items())), tuple(types or ()))
        if key not in cache:
            adapter.reset_configuration()
            adapter.apply_configuration(cfg)
            sel = [c for c in cases if types is None or c.metadata["question_type"] in types]
            evals = [evaluate_case(c, adapter.execute_query(c.question), EVS, 5, PRICE) for c in sel]
            cache[key] = aggregate(evals).metrics
        return cache[key]

    return _run


def test_larger_chunks_improve_context_completeness_but_cost_more(run):
    small = run(chunk_size=300, chunk_overlap=0, top_k=5)
    large = run(chunk_size=1500, chunk_overlap=0, top_k=5)
    assert large["context_recall"] > small["context_recall"] + 0.1  # clauses kept whole
    assert large["cost_per_query"] > small["cost_per_query"] * 1.5  # but far more input tokens
    # NOTE (honest limitation): the spec's "small chunks improve precision" effect is NOT
    # reproduced at chunk-level context precision in this simulation (see ARCHITECTURE.md).


def test_sparse_retrieval_is_blind_to_synonyms_and_hybrid_repairs_it(run):
    cfg = dict(top_k=3, chunk_size=500, chunk_overlap=50, chunking_strategy="recursive")
    sparse = run(["paraphrase"], retrieval_strategy="sparse", **cfg)
    hybrid = run(["paraphrase"], retrieval_strategy="hybrid", **cfg)
    dense = run(["paraphrase"], retrieval_strategy="dense", **cfg)
    assert hybrid["context_recall"] > sparse["context_recall"] + 0.1
    assert dense["context_recall"] > sparse["context_recall"] + 0.1
    # NOTE (honest limitation): hybrid does not beat dense here and exact-code questions are
    # solved equally by every strategy, so "hybrid improves recall over dense" is NOT shown.


def test_excessive_top_k_decreases_context_precision_and_raises_cost(run):
    lean = run(top_k=4)
    greedy = run(top_k=16)
    assert greedy["context_precision"] < lean["context_precision"] - 0.1
    assert greedy["cost_per_query"] > lean["cost_per_query"] * 1.5
    assert greedy["p95_latency_ms"] > lean["p95_latency_ms"]


def test_reranking_improves_ranking_quality_at_a_latency_price(run):
    cfg = dict(retrieval_strategy="dense", top_k=3, chunk_size=500, chunk_overlap=50)
    off = run(**cfg)
    on = run(reranker_enabled=True, reranker_candidate_pool=30, **cfg)
    assert on["mrr"] > off["mrr"]
    assert on["p95_latency_ms"] > off["p95_latency_ms"]


def test_poor_prompt_lowers_answer_quality(run):
    bad = run(system_prompt_version="v1", temperature=0.6)
    good = run(system_prompt_version="v2", temperature=0.0)
    assert good["answer_correctness"] > bad["answer_correctness"] + 0.05
    assert good["hallucination_rate"] < bad["hallucination_rate"]


def test_excessive_generation_length_increases_cost_and_latency(run):
    short = run(system_prompt_version="v3", max_output_tokens=128)
    long = run(system_prompt_version="v3", max_output_tokens=1024)
    assert long["cost_per_query"] > short["cost_per_query"] * 1.3
    assert long["p95_latency_ms"] > short["p95_latency_ms"]


def test_poor_retrieval_causes_unsupported_answers(run):
    good = run(retrieval_strategy="hybrid", chunk_size=500, chunk_overlap=50, top_k=6)
    starved = run(retrieval_strategy="dense", chunk_size=300, chunk_overlap=0, top_k=1)
    assert starved["recall@k"] < good["recall@k"]
    assert starved["hallucination_rate"] > good["hallucination_rate"]


def test_abstention_threshold_trades_hallucinations_against_answer_correctness(run):
    never = run(abstention_threshold=0.0, system_prompt_version="v2")
    gate = run(abstention_threshold=0.7, system_prompt_version="v2")
    strict = run(abstention_threshold=0.9, system_prompt_version="v2")
    assert gate["hallucination_rate"] < never["hallucination_rate"] - 0.1
    assert strict["answer_correctness"] < never["answer_correctness"] - 0.1  # over-abstaining hurts
