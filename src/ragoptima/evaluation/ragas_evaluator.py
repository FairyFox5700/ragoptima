"""Optional LLM-judge evaluator backed by RAGAS.

This fills the "no LLM-as-judge" gap documented in ARCHITECTURE.md ("Not built"), but it is
**opt-in only** and intentionally kept out of :func:`ragoptima.evaluation.evaluators.
default_evaluators`:

- It requires a real LLM (local via Ollama by default, or any LangChain-compatible chat model)
  and therefore breaks milestone 1's "no paid API / fully deterministic" guarantee.
- LLM-judge scores are not perfectly reproducible even at temperature 0, so results may vary
  slightly run to run - unlike every other evaluator in this package.
- Judge calls are comparatively slow and (for hosted providers) cost money per call, so this
  evaluator should be used sparingly - e.g. only on the validation/holdout evaluation of a
  handful of finalist configurations, never inside a large TPE/NSGA-II search loop.

The ``ragas`` and ``langchain-ollama`` packages are optional dependencies (``pip install
ragoptima[ragas]``). They are imported lazily so the rest of RAGOptima works without them
installed.
"""

from __future__ import annotations

from typing import Any

from ragoptima.evaluation.evaluators import EvalContext, Evaluator, EvaluatorOutput, MetricKind

DEFAULT_OLLAMA_MODEL = "llama3.2"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"


class RagasEvaluator(Evaluator):
    """Scores ``faithfulness``, ``answer_relevancy`` and ``context_precision`` via RAGAS.

    All three metrics are labelled ``llm_judge`` (never ``reference``/``measured``) so callers
    and reports can tell them apart from this package's deterministic, lexical metrics of the
    same name (``faithfulness`` from :class:`HallucinationEvaluator`, ``context_precision`` from
    :class:`RetrievalEvaluator`). Prefix with ``ragas_`` makes the distinction explicit in
    metrics dictionaries.
    """

    evaluator_id = "ragas"
    evaluator_name = "RAGAS (LLM-judge, opt-in)"
    description = (
        "Faithfulness, answer relevancy and context precision scored by an LLM judge via the "
        "RAGAS library. Opt-in only: requires a real LLM, is not fully deterministic, and is "
        "comparatively slow/costly - use on a small number of finalist configurations, not "
        "during the main search loop."
    )
    supported_inputs = ("response.answer", "retrieved_documents", "expected_answer")
    metric_kinds: dict[str, MetricKind] = {
        "ragas_faithfulness": "llm_judge",
        "ragas_answer_relevancy": "llm_judge",
        "ragas_context_precision": "llm_judge",
    }
    result_schema = dict(metric_kinds)

    def __init__(self, llm: Any = None, embeddings: Any = None) -> None:
        """``llm``/``embeddings`` are pre-built LangChain-compatible wrappers. If omitted, a
        local Ollama chat model + embedding model are built lazily on first use via
        :func:`default_ollama_llm` / :func:`default_ollama_embeddings`."""
        self._llm = llm
        self._embeddings = embeddings

    def evaluate(self, ctx: EvalContext) -> EvaluatorOutput:
        try:
            from ragas import SingleTurnSample
            from ragas.llms import LangchainLLMWrapper
            from ragas.metrics import AnswerRelevancy, ContextPrecision, Faithfulness
        except ImportError as exc:  # pragma: no cover - exercised only without the extra
            raise RuntimeError(
                "RagasEvaluator requires the optional 'ragas' extra: "
                "pip install ragoptima[ragas]"
            ) from exc

        llm = self._llm or default_ollama_llm()
        embeddings = self._embeddings or default_ollama_embeddings()
        judge_llm = LangchainLLMWrapper(llm)

        sample = SingleTurnSample(
            user_input=ctx.case.question,
            response=ctx.response.answer,
            retrieved_contexts=ctx.retrieved_texts or [""],
            reference=ctx.case.expected_answer or "",
        )

        metrics: dict[str, float | None] = {}
        details: dict[str, Any] = {}

        faithfulness = Faithfulness(llm=judge_llm)
        metrics["ragas_faithfulness"] = _safe_score(faithfulness, sample, details, "faithfulness")

        answer_relevancy = AnswerRelevancy(llm=judge_llm, embeddings=embeddings)
        metrics["ragas_answer_relevancy"] = _safe_score(
            answer_relevancy, sample, details, "answer_relevancy"
        )

        if ctx.case.expected_answer:
            context_precision = ContextPrecision(llm=judge_llm)
            metrics["ragas_context_precision"] = _safe_score(
                context_precision, sample, details, "context_precision"
            )
        else:
            metrics["ragas_context_precision"] = None

        return EvaluatorOutput(metrics=metrics, details=details)


def _safe_score(metric: Any, sample: Any, details: dict[str, Any], name: str) -> float | None:
    """RAGAS metrics raise on judge/parsing failures; surface that as ``None`` (undefined)
    rather than letting one flaky LLM call abort the whole evaluation."""
    try:
        score = metric.single_turn_score(sample)
        return float(score)
    except Exception as exc:  # noqa: BLE001 - deliberately broad: any judge failure is `None`
        details[f"{name}_error"] = str(exc)
        return None


def default_ollama_llm(
    model: str = DEFAULT_OLLAMA_MODEL, base_url: str = DEFAULT_OLLAMA_BASE_URL
) -> Any:
    """Build a local Ollama chat model for judging. Requires ``langchain-ollama`` and a running
    ``ollama serve`` with ``model`` pulled (``ollama pull llama3.2``)."""
    try:
        from langchain_ollama import ChatOllama
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RuntimeError(
            "default_ollama_llm requires the optional 'ragas' extra: "
            "pip install ragoptima[ragas]"
        ) from exc
    return ChatOllama(model=model, base_url=base_url, temperature=0.0)


def default_ollama_embeddings(
    model: str = "nomic-embed-text", base_url: str = DEFAULT_OLLAMA_BASE_URL
) -> Any:
    """Build a local Ollama embedding model (needed by ``AnswerRelevancy``). Requires
    ``ollama pull nomic-embed-text``."""
    try:
        from langchain_ollama import OllamaEmbeddings
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RuntimeError(
            "default_ollama_embeddings requires the optional 'ragas' extra: "
            "pip install ragoptima[ragas]"
        ) from exc
    return OllamaEmbeddings(model=model, base_url=base_url)
