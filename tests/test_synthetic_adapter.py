"""Slice 4b: RAGAdapter contract + the simulated reference pipeline's mechanics."""

import pytest

from ragoptima.adapters.base import AdapterError, RAGAdapter, UnsupportedParameterError
from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.synthetic.corpus import build_world


@pytest.fixture(scope="module")
def world():
    return build_world(seed=7)


@pytest.fixture
def adapter(world) -> SyntheticRAGAdapter:
    a = SyntheticRAGAdapter(world)
    a.connect()
    return a


def test_is_a_rag_adapter(adapter):
    assert isinstance(adapter, RAGAdapter)


def test_requires_connect_before_query(world):
    a = SyntheticRAGAdapter(world)
    with pytest.raises(AdapterError, match="connect"):
        a.execute_query("anything?")


def test_health_and_capabilities(adapter):
    h = adapter.health_check()
    assert h.healthy and h.simulated
    caps = adapter.get_capabilities()
    assert caps.simulated is True
    assert "chunk_size" in caps.supported_parameters
    assert "chunk_size" in caps.requires_reindex
    assert "top_k" in caps.per_request
    assert "dense" in caps.retrieval_methods and "hybrid" in caps.retrieval_methods
    # honesty: spec parameters that the simulation does not model are declared, not faked
    assert "parent_chunk_size" in caps.unsupported_parameters
    assert not set(caps.unsupported_parameters) & set(caps.supported_parameters)


def test_default_configuration_is_demo_baseline(adapter):
    cfg = adapter.get_configuration()
    assert cfg["chunk_size"] == 1000 and cfg["top_k"] == 5 and cfg["retrieval_strategy"] == "dense"


def test_validate_configuration_reports_errors(adapter):
    assert adapter.validate_configuration({"top_k": 8}).valid
    bad = adapter.validate_configuration({"chunk_size": 200, "chunk_overlap": 250})
    assert not bad.valid and bad.errors


def test_apply_invalid_configuration_raises_and_keeps_old(adapter):
    with pytest.raises(AdapterError):
        adapter.apply_configuration({"top_k": 999})
    assert adapter.get_configuration()["top_k"] == 5


def test_apply_unsupported_parameter_is_never_silently_accepted(adapter):
    with pytest.raises(UnsupportedParameterError):
        adapter.apply_configuration({"warp_drive": 9})


def test_apply_reports_reindex_only_when_needed(adapter):
    r = adapter.apply_configuration({"top_k": 9})
    assert r.requires_reindex is False
    r = adapter.apply_configuration({"chunk_size": 400})
    assert r.requires_reindex is True
    r = adapter.apply_configuration({"top_k": 3})  # same index as before
    assert r.requires_reindex is False


def test_reset_restores_defaults(adapter):
    adapter.apply_configuration({"top_k": 9, "chunk_size": 400})
    adapter.reset_configuration()
    assert adapter.get_configuration()["top_k"] == 5
    assert adapter.get_configuration()["chunk_size"] == 1000


def test_query_returns_structured_simulated_response(adapter, world):
    case = world.dataset.cases[0]
    r = adapter.execute_query(case.question)
    assert r.simulated is True
    assert r.retrieved_documents and len(r.retrieved_documents) <= 5
    assert r.latency_ms > 0 and r.token_usage.input > 0
    assert set(r.latency_breakdown) >= {"retrieval", "generation"}
    meta = adapter.get_execution_metadata()
    assert meta["index_key"] and meta["n_chunks"] > 0 and meta["simulated"] is True


def test_queries_are_deterministic(adapter, world):
    q = world.dataset.cases[3].question
    a, b = adapter.execute_query(q), adapter.execute_query(q)
    assert a.answer == b.answer
    assert a.latency_ms == b.latency_ms
    assert [d.chunk_id for d in a.retrieved_documents] == [d.chunk_id for d in b.retrieved_documents]


def test_two_adapter_instances_do_not_share_state(world):
    a, b = SyntheticRAGAdapter(world), SyntheticRAGAdapter(world)
    a.connect()
    b.connect()
    a.apply_configuration({"top_k": 12})
    assert b.get_configuration()["top_k"] == 5


def test_chunking_strategies_cover_all_text_and_respect_size(adapter, world):
    for strategy in ("fixed", "recursive", "semantic"):
        adapter.apply_configuration({"chunking_strategy": strategy, "chunk_size": 300, "chunk_overlap": 50})
        r = adapter.execute_query(world.dataset.cases[0].question)
        meta = adapter.get_execution_metadata()
        assert meta["n_chunks"] > len(world.documents), strategy
        assert meta["max_chunk_words"] <= 300 + 60, strategy  # allow sentence-granular overshoot
        assert r.retrieved_documents


def test_retrieval_strategies_all_run(adapter, world):
    for strat in ("dense", "sparse", "hybrid", "multi_query"):
        adapter.apply_configuration({"retrieval_strategy": strat})
        assert adapter.execute_query(world.dataset.cases[1].question).retrieved_documents


def test_reranker_adds_latency_and_billable_candidates(adapter, world):
    q = world.dataset.cases[2].question
    base = adapter.execute_query(q)
    adapter.apply_configuration({"reranker_enabled": True, "reranker_candidate_pool": 30})
    rr = adapter.execute_query(q)
    assert rr.latency_breakdown["rerank"] > 0
    assert base.latency_breakdown.get("rerank", 0) == 0
    assert rr.metadata["billable"]["rerank_candidates"] == 30
