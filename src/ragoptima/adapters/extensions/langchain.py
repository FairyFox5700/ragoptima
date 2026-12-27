"""LangChain adapter (optional extra: ``pip install 'ragoptima[langchain]'``).

The operator supplies a factory ``config -> Runnable``. The adapter calls ``runnable.invoke`` and
normalises common LangChain output shapes (``create_retrieval_chain`` -> ``answer``/``context``,
``RetrievalQA`` -> ``result``/``source_documents``, plain strings, message objects).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ragoptima.adapters.base import AdapterError, RetrievedDocument, TokenUsage
from ragoptima.adapters.extensions.base import (
    FrameworkAdapter,
    doc_identity,
    first_present,
    score_of,
)

ANSWER_KEYS = ("answer", "result", "output", "output_text", "text", "response")
DOC_KEYS = ("context", "source_documents", "documents", "retrieved_documents")


class LangChainRAGAdapter(FrameworkAdapter):
    framework = "LangChain"
    extra = "langchain"
    module = "langchain_core"

    def __init__(self, *args: Any, input_builder: Callable[[str], Any] | None = None,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._input_builder = input_builder or (lambda q: {"input": q, "query": q, "question": q})

    def _invoke(self, pipeline: Any, query: str) -> tuple[str, list[RetrievedDocument],
                                                          list[str], TokenUsage | None]:
        out = pipeline.invoke(self._input_builder(query))
        usage: TokenUsage | None = None
        docs_raw: list[Any] = []
        if isinstance(out, str):
            answer = out
        elif isinstance(out, dict):
            raw = first_present(out, ANSWER_KEYS)
            if raw is None:
                raise AdapterError(f"LangChain output has none of the answer keys {ANSWER_KEYS}; "
                                   f"got keys {sorted(out)}")
            answer, usage = self._text_and_usage(raw)
            found = first_present(out, DOC_KEYS)
            docs_raw = list(found) if isinstance(found, list) else []
        else:
            answer, usage = self._text_and_usage(out)
        docs: list[RetrievedDocument] = []
        for i, d in enumerate(docs_raw):
            meta = dict(getattr(d, "metadata", None) or {})
            text = getattr(d, "page_content", None)
            if text is None:
                text = d if isinstance(d, str) else str(d)
            doc_id, chunk_id = doc_identity(meta, f"doc-{i}")
            docs.append(RetrievedDocument(
                doc_id=doc_id, chunk_id=f"{chunk_id}#{i}" if chunk_id == doc_id else chunk_id,
                text=str(text), score=score_of(first_present(meta, ("score", "relevance_score")))))
        return answer, docs, [], usage

    @staticmethod
    def _text_and_usage(obj: Any) -> tuple[str, TokenUsage | None]:
        if isinstance(obj, str):
            return obj, None
        content = getattr(obj, "content", None)
        if isinstance(content, str):
            um = getattr(obj, "usage_metadata", None)
            usage = (TokenUsage(input=int(um.get("input_tokens", 0)),
                                output=int(um.get("output_tokens", 0)))
                     if isinstance(um, dict) else None)
            return content, usage
        raise AdapterError(f"cannot read an answer from LangChain output of type "
                           f"{type(obj).__name__}")
