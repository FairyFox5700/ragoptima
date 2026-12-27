"""LlamaIndex adapter (optional extra: ``pip install 'ragoptima[llamaindex]'``).

The operator supplies a factory ``config -> query engine``. The adapter calls
``engine.query(question)`` and reads ``response`` / ``source_nodes`` (duck-typed).
"""

from __future__ import annotations

from typing import Any

from ragoptima.adapters.base import AdapterError, RetrievedDocument, TokenUsage
from ragoptima.adapters.extensions.base import FrameworkAdapter, first_present, score_of


class LlamaIndexRAGAdapter(FrameworkAdapter):
    framework = "LlamaIndex"
    extra = "llamaindex"
    module = "llama_index.core"

    def _invoke(self, pipeline: Any, query: str) -> tuple[str, list[RetrievedDocument],
                                                          list[str], TokenUsage | None]:
        resp = pipeline.query(query)
        text = getattr(resp, "response", None)
        if text is None and not hasattr(resp, "source_nodes"):
            raise AdapterError(f"cannot read a LlamaIndex response from {type(resp).__name__}")
        answer = text if isinstance(text, str) else ""
        docs: list[RetrievedDocument] = []
        for i, nws in enumerate(getattr(resp, "source_nodes", None) or []):
            node = getattr(nws, "node", nws)
            meta = dict(getattr(node, "metadata", None) or {})
            node_id = str(getattr(node, "node_id", None) or getattr(node, "id_", None) or f"node-{i}")
            ref = getattr(node, "ref_doc_id", None)
            named = first_present(meta, ("doc_id", "document_id", "source", "file_name"))
            doc_id = str(named) if named is not None else str(ref) if ref else node_id
            content = node.get_content() if hasattr(node, "get_content") else str(node)
            docs.append(RetrievedDocument(doc_id=doc_id, chunk_id=node_id, text=str(content),
                                          score=score_of(getattr(nws, "score", None))))
        return answer, docs, [], None
