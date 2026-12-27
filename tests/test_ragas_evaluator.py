"""Tests for the optional RAGAS LLM-judge evaluator (src/ragoptima/evaluation/ragas_evaluator.py).

This evaluator is opt-in and depends on the 'ragas' extra (`pip install ragoptima[ragas]`) plus
a running local Ollama server. These tests only check the parts that don't require that extra or
a live LLM: construction, metric/kind labelling, registry compatibility, and the clear error
raised when the optional dependency is missing. A real judging run is exercised separately
(manually / in an environment with Ollama installed) and is out of scope for the default suite.
"""

import pytest

from ragoptima.evaluation.evaluators import Evaluator, EvaluatorRegistry
from ragoptima.evaluation.ragas_evaluator import RagasEvaluator

ragas = pytest.importorskip("ragas", reason="optional 'ragas' extra not installed")


def test_ragas_evaluator_is_an_evaluator():
    ev = RagasEvaluator()
    assert isinstance(ev, Evaluator)
    assert ev.evaluator_id == "ragas"


def test_ragas_metrics_are_labelled_llm_judge():
    ev = RagasEvaluator()
    assert set(ev.metric_kinds) == {
        "ragas_faithfulness",
        "ragas_answer_relevancy",
        "ragas_context_precision",
    }
    assert all(kind == "llm_judge" for kind in ev.metric_kinds.values())


def test_ragas_metric_names_do_not_collide_with_builtin_lexical_metrics():
    # `faithfulness`/`context_precision` already exist as deterministic, lexical metrics
    # (HallucinationEvaluator / RetrievalEvaluator). The ragas_ prefix must keep them distinct.
    from ragoptima.evaluation.evaluators import default_evaluators

    builtin_metric_names = {
        name for ev in default_evaluators().list() for name in ev.metric_kinds
    }
    assert builtin_metric_names.isdisjoint(RagasEvaluator.metric_kinds)


def test_ragas_evaluator_registers_alongside_default_evaluators():
    from ragoptima.evaluation.evaluators import default_evaluators

    reg: EvaluatorRegistry = default_evaluators()
    reg.register(RagasEvaluator())
    assert reg.get("ragas") is not None


def test_default_ollama_helpers_raise_clear_error_without_langchain_ollama(monkeypatch):
    import builtins

    from ragoptima.evaluation import ragas_evaluator as mod

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "langchain_ollama":
            raise ImportError("simulated: langchain-ollama not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="ragoptima\\[ragas\\]"):
        mod.default_ollama_llm()
    with pytest.raises(RuntimeError, match="ragoptima\\[ragas\\]"):
        mod.default_ollama_embeddings()
