"""Shared catalogue of parameter ids from the product spec that no built-in registry models.

Adapters report these as *unsupported* (never silently ignored) so that an unsupported knob can
never be "tested" by the optimizer.
"""

from __future__ import annotations

SPEC_PARAMETERS_NOT_MODELLED: tuple[str, ...] = (
    "semantic_chunk_threshold", "parent_chunk_size", "child_chunk_size",
    "metadata_extraction_enabled", "document_cleaning_enabled", "embedding_dimensions",
    "normalization", "similarity_metric", "embedding_batch_size", "similarity_threshold",
    "dense_weight", "query_expansion_enabled", "query_rewriting_enabled",
    "metadata_filtering_enabled", "multi_query_enabled", "reranker_model", "reranker_top_n",
    "reranker_threshold", "generation_model", "context_format", "citation_mode",
    "context_window_budget", "parent_child_retrieval", "contextual_retrieval",
    "query_decomposition", "hierarchical_retrieval", "multi_vector_retrieval",
)
