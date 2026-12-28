"""A deterministic fake *black-box* RAG service plus a matching labelled dataset.

Behaviour (what an optimizer can learn): the right document is returned at rank ``i % 4``, so
it is only retrieved when ``top_k > i % 4``; the answer is right only when the document was
retrieved. Latency and token usage grow with ``top_k`` (a real quality/cost trade-off). Every
request is recorded by :class:`LocalServer`, so tests can audit exactly what was sent.
"""

from __future__ import annotations

from typing import Any

from tests.support.http_server import LocalServer, Recorded, Reply

SECRET = "sk-fake-rag-0123456789"
N_CASES = 60
WORDS = ["indemnity", "arbitration", "tenancy", "warranty", "licence", "royalty", "escrow",
         "novation", "lien", "tort", "covenant"]


def question(i: int) -> str:
    return (f"{WORDS[i % 11]} {WORDS[(i * 3 + 1) % 11]} clause {i} duties of party "
            f"{chr(65 + i % 26)}{i} under schedule {i * 7}")


QUESTIONS = {question(i): i for i in range(N_CASES)}


def dataset_cases() -> list[dict[str, Any]]:
    return [{"id": f"q{i}", "question": question(i), "expected_answer": f"answer {i}",
             "expected_document_ids": [f"doc-{i}"], "category": f"cat{i % 3}"}
            for i in range(N_CASES)]


def make_handler(*, report_tokens: bool = True, secret: str = SECRET):
    def handler(rec: Recorded) -> Reply:
        if rec.path == "/api/health":
            return Reply(body={"status": "ok"})
        if rec.path != "/api/v1/query":
            return Reply(status=404, body={"error": "nope"})
        if rec.headers.get("authorization") != f"Bearer {secret}":
            return Reply(status=401, body={"error": "bad key"})
        body = rec.json
        i = QUESTIONS[body["input"]["question"]]
        k = int(body["options"]["k"])
        hit = (i % 4) < k
        docs = [{"doc": f"doc-{i}" if j == i % 4 else f"doc-{(i + 1 + j) % N_CASES}",
                 "content": f"text {j}", "sim": 1.0 - j / 10} for j in range(k)]
        meta: dict[str, Any] = {"latency_ms": 20 + 10 * k}
        if report_tokens:
            meta["usage"] = {"in": 100 + 60 * k, "out": 20}
        return Reply(body={"data": {"answer": f"answer {i}" if hit else "I do not know",
                                    "sources": docs, "citations": [f"doc-{i}"] if hit else [],
                                    "abstained": not hit}, "meta": meta})

    return handler


def connector_spec(base_url: str, *, secret_ref: str = "conn:rag-prod#api_key",
                   report_tokens: bool = True, baseline_top_k: int = 1,
                   health: bool = True) -> dict[str, Any]:
    resp: dict[str, Any] = {
        "answer_path": "data.answer", "documents_path": "data.sources",
        "document": {"id_path": "doc", "text_path": "content", "score_path": "sim"},
        "citations_path": "data.citations", "abstained_path": "data.abstained",
        "latency_ms_path": "meta.latency_ms"}
    if report_tokens:
        resp.update(input_tokens_path="meta.usage.in", output_tokens_path="meta.usage.out")
    spec = {
        "base_url": base_url + "/api",
        "request": {"method": "POST", "path": "/v1/query", "question_path": "input.question",
                    "body_template": {"options": {}}},
        "response": resp,
        "auth": {"type": "bearer", "secret_ref": secret_ref},
        "parameters": {"top_k": {"target": "body", "path": "options.k"},
                       "chunk_size": {"target": "header", "path": "X-Chunk-Size",
                                      "mode": "reindex"}},
        "baseline_configuration": {"top_k": baseline_top_k},
        "health": {"path": "/health"},
        "timeouts": {"connect_seconds": 2, "read_seconds": 5, "total_seconds": 10},
        "retries": {"max_retries": 1, "backoff_seconds": 0.01},
    }
    if not health:
        del spec["health"]
    return spec


def start_server(**kw: Any) -> LocalServer:
    srv = LocalServer(make_handler(**kw))
    return srv.start()
