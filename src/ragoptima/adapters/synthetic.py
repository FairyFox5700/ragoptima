"""RAGAdapter over the simulated reference pipeline."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ragoptima.adapters.base import (
    AdapterError,
    ApplyResult,
    Capabilities,
    HealthStatus,
    RAGAdapter,
    RAGResponse,
    RetrievedDocument,
    TokenUsage,
    UnsupportedParameterError,
    ValidationOutcome,
)
from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.synthetic.corpus import SyntheticWorld
from ragoptima.synthetic.pipeline import SyntheticPipeline

# Parameters from the product spec that this simulation does NOT model. Declared, never faked.
UNSUPPORTED = [
    "semantic_chunk_threshold", "parent_chunk_size", "child_chunk_size",
    "metadata_extraction_enabled", "document_cleaning_enabled", "embedding_dimensions",
    "normalization", "similarity_metric", "embedding_batch_size", "similarity_threshold",
    "dense_weight", "query_expansion_enabled", "query_rewriting_enabled",
    "metadata_filtering_enabled", "multi_query_enabled", "reranker_model", "reranker_top_n",
    "reranker_threshold", "generation_model", "context_format", "citation_mode",
    "context_window_budget", "parent_child_retrieval", "contextual_retrieval",
    "query_decomposition", "hierarchical_retrieval", "multi_vector_retrieval",
]


class SyntheticRAGAdapter(RAGAdapter):
    """Native adapter for the deterministic synthetic legal RAG. All outputs are SIMULATED."""

    def __init__(self, world: SyntheticWorld, registry: ConfigurationRegistry | None = None) -> None:
        self.world = world
        self.registry = registry or default_registry()
        self._pipeline: SyntheticPipeline | None = None
        self._config: dict[str, Any] = self.registry.defaults()
        self._last_meta: dict[str, Any] = {}

    # --- lifecycle
    def connect(self) -> None:
        self._pipeline = SyntheticPipeline(self.world)

    def health_check(self) -> HealthStatus:
        ok = self._pipeline is not None
        return HealthStatus(healthy=ok, simulated=True,
                            detail="synthetic pipeline ready" if ok else "not connected")

    def get_capabilities(self) -> Capabilities:
        ids = [p.id for p in self.registry.parameters]
        reg = self.registry.get
        return Capabilities(
            simulated=True,
            supported_parameters=ids,
            unsupported_parameters=[u for u in UNSUPPORTED if u not in ids],
            requires_reindex=[i for i in ids if reg(i).requires_reindex],
            per_request=[i for i in ids if not reg(i).requires_reindex],
            requires_infrastructure_change=[],
            retrieval_methods=list(reg("retrieval_strategy").choices or ()),
            embedding_providers=["simulated"],
            generation_providers=["simulated"],
        )

    # --- configuration
    def get_configuration(self) -> dict[str, Any]:
        return dict(self._config)

    def validate_configuration(self, values: Mapping[str, Any]) -> ValidationOutcome:
        res = self.registry.validate({**self._config, **values})
        return ValidationOutcome(valid=res.valid, errors=res.errors)

    def apply_configuration(self, values: Mapping[str, Any]) -> ApplyResult:
        caps = set(self.registry.get(p.id).id for p in self.registry.parameters)
        unknown = [k for k in values if k not in caps]
        if unknown:
            raise UnsupportedParameterError(
                f"parameters not supported by this adapter: {sorted(unknown)}")
        merged = {**self._config, **values}
        res = self.registry.validate(merged)
        if not res.valid:
            raise AdapterError("invalid configuration: " + "; ".join(res.errors))
        new = self.registry.normalize(merged)
        reindex = self.registry.requires_reindex(self._config, new)
        self._config = new
        return ApplyResult(applied=dict(values), requires_reindex=reindex)

    def reset_configuration(self) -> None:
        self._config = self.registry.defaults()

    # --- execution
    def execute_query(self, query: str) -> RAGResponse:
        if self._pipeline is None:
            raise AdapterError("adapter is not connected; call connect() first")
        result = self._pipeline.run(query, self._config)
        gen = result.generation
        index = self._pipeline.get_index(self._config)
        self._last_meta = {
            "simulated": True, "index_key": index.key, "n_chunks": len(index.chunks),
            "max_chunk_words": index.max_chunk_words,
        }
        return RAGResponse(
            answer=gen.answer,
            retrieved_documents=[
                RetrievedDocument(doc_id=c.doc_id, chunk_id=c.chunk_id, text=c.text, score=s)
                for c, s in result.chunks
            ],
            citations=gen.citations,
            abstained=gen.abstained,
            latency_ms=sum(result.latency_breakdown.values()),
            latency_breakdown=result.latency_breakdown,
            token_usage=TokenUsage(input=gen.input_tokens, output=gen.output_tokens),
            metadata={**result.metadata, "billable": result.billable,
                      "embedding_model": self._config["embedding_model"]},
            simulated=True,
        )

    def get_execution_metadata(self) -> dict[str, Any]:
        return dict(self._last_meta)
