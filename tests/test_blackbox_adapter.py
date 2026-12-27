"""Phase 2: black-box HTTP adapter against a REAL local HTTP server.

Covers wire format, response parsing, auth, retries/backoff, timeouts, size limits, redirects,
slow responses, DNS pinning and SSRF policy, capability discovery and honesty.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from ragoptima.adapters.base import AdapterError, UnsupportedParameterError
from ragoptima.connectors.blackbox import BlackBoxHTTPAdapter
from ragoptima.connectors.secrets import EnvSecretResolver
from ragoptima.connectors.spec import BlackBoxConnectorSpec
from ragoptima.connectors.ssrf import EgressPolicy
from tests.support.http_server import LocalServer, Recorded, Reply

LOCAL = EgressPolicy(allow_private_networks=True, allow_insecure_http=True)
SECRET = "sk-test-SECRET-123456"
ENV = EnvSecretResolver({"TEST_RAG_KEY": SECRET})

OK_BODY = {
    "data": {
        "answer": "The notice period is 30 days.",
        "sources": [
            {"doc": "contract-1", "chunk": "c1-3", "content": "notice period of 30 days", "sim": 0.91},
            {"doc": "contract-2", "chunk": "c2-1", "content": "other text", "sim": 0.40},
        ],
        "citations": ["contract-1"],
        "abstained": False,
    },
    "meta": {"latency_ms": 123.5, "usage": {"in": 400, "out": 50}, "model": "demo-llm"},
}


def spec_dict(url: str, **over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "base_url": url + "/api",
        "request": {"method": "POST", "path": "/v1/query", "question_path": "input.question",
                    "body_template": {"options": {"stream": False}}},
        "response": {
            "answer_path": "data.answer", "documents_path": "data.sources",
            "document": {"id_path": "doc", "chunk_id_path": "chunk", "text_path": "content",
                         "score_path": "sim"},
            "citations_path": "data.citations", "abstained_path": "data.abstained",
            "latency_ms_path": "meta.latency_ms", "input_tokens_path": "meta.usage.in",
            "output_tokens_path": "meta.usage.out", "metadata_paths": {"model": "meta.model"},
        },
        "auth": {"type": "bearer", "secret_ref": "env:TEST_RAG_KEY"},
        "headers": {"X-Tenant": "acme"},
        "parameters": {
            "top_k": {"target": "body", "path": "options.k"},
            "retrieval_strategy": {"target": "body", "path": "options.mode", "value_map": {
                "dense": "vector", "sparse": "keyword", "hybrid": "mix", "multi_query": "mq"}},
            "bm25_weight": {"target": "query", "path": "alpha"},
            "chunk_size": {"target": "header", "path": "X-Chunk-Size", "mode": "reindex"},
            "embedding_model": {"path": "embedding", "mode": "infrastructure"},
        },
        "health": {"path": "/health"},
        "timeouts": {"connect_seconds": 2, "read_seconds": 2, "total_seconds": 5},
        "retries": {"max_retries": 2, "backoff_seconds": 0.01},
    }
    d.update(over)
    return d


def make(server: LocalServer, policy: EgressPolicy = LOCAL, sleeps: list[float] | None = None,
         connect: bool = True, **over: Any) -> BlackBoxHTTPAdapter:
    spec = BlackBoxConnectorSpec.model_validate(spec_dict(server.url, **over))
    ad = BlackBoxHTTPAdapter(spec, policy=policy, secrets=ENV,
                             sleep=(sleeps.append if sleeps is not None else (lambda s: None)))
    if connect:
        ad.connect()
    return ad


def ok_handler(rec: Recorded) -> Reply:
    if rec.path == "/api/health":
        return Reply(body={"status": "ok"})
    return Reply(body=OK_BODY)


# --- wire format ------------------------------------------------------------------------


def test_request_shape_on_the_wire(local_server):
    local_server.handler = ok_handler
    ad = make(local_server)
    ad.execute_query("What is the notice period?")
    (req,) = local_server.by_path("/api/v1/query")
    assert req.method == "POST"
    assert req.json == {"input": {"question": "What is the notice period?"},
                        "options": {"stream": False, "k": 5, "mode": "vector"}}
    assert req.headers["authorization"] == f"Bearer {SECRET}"
    assert req.headers["x-tenant"] == "acme" and req.headers["x-chunk-size"] == "1000"
    assert req.headers["content-type"] == "application/json"
    assert req.headers["accept-encoding"] == "identity"
    assert req.query == {}  # bm25_weight is inactive for dense retrieval -> not sent
    assert "embedding" not in str(req.json)  # infrastructure parameter never sent


def test_applied_configuration_changes_the_wire_format(local_server):
    local_server.handler = ok_handler
    ad = make(local_server)
    res = ad.apply_configuration({"top_k": 9, "retrieval_strategy": "hybrid", "bm25_weight": 0.7,
                                  "chunk_size": 600})
    assert res.requires_reindex is True
    ad.execute_query("q")
    req = local_server.by_path("/api/v1/query")[0]
    assert req.json["options"] == {"stream": False, "k": 9, "mode": "mix"}
    assert req.query == {"alpha": ["0.7"]}
    assert req.headers["x-chunk-size"] == "600"
    ad.reset_configuration()
    assert ad.get_configuration()["top_k"] == 5


def test_get_method_uses_query_string(local_server):
    local_server.handler = ok_handler
    ad = make(local_server, request={"method": "GET", "path": "/v1/query", "question_path": "q"},
              parameters={"top_k": {"target": "query", "path": "k"},
                          "reranker_enabled": {"target": "header", "path": "X-Rerank"}})
    ad.apply_configuration({"top_k": 3, "reranker_enabled": True})
    ad.execute_query("hello world & more")
    (req,) = local_server.by_path("/api/v1/query")
    assert req.method == "GET" and req.body == b""
    assert req.query["q"] == ["hello world & more"] and req.query["k"] == ["3"]
    assert req.headers["x-rerank"] == "true"


@pytest.mark.parametrize("auth,check", [
    ({"type": "api_key_header", "secret_ref": "env:TEST_RAG_KEY", "header_name": "X-Api-Key"},
     lambda r: r.headers["x-api-key"] == SECRET and "authorization" not in r.headers),
    ({"type": "api_key_query", "secret_ref": "env:TEST_RAG_KEY", "query_param": "key"},
     lambda r: r.query["key"] == [SECRET]),
    ({"type": "basic", "username": "bob", "secret_ref": "env:TEST_RAG_KEY"},
     lambda r: r.headers["authorization"].startswith("Basic ")),
    ({"type": "none"}, lambda r: "authorization" not in r.headers),
])
def test_auth_modes(local_server, auth, check):
    local_server.handler = ok_handler
    make(local_server, auth=auth).execute_query("q")
    assert check(local_server.by_path("/api/v1/query")[0])


def test_missing_secret_fails_clearly_without_leaking(local_server):
    spec = BlackBoxConnectorSpec.model_validate(spec_dict(local_server.url))
    ad = BlackBoxHTTPAdapter(spec, policy=LOCAL, secrets=EnvSecretResolver({}))
    with pytest.raises(AdapterError, match="env:TEST_RAG_KEY"):
        ad.connect()
    assert local_server.requests == []


# --- response parsing -------------------------------------------------------------------


def test_response_is_mapped_into_ragresponse(local_server):
    local_server.handler = ok_handler
    r = make(local_server).execute_query("q")
    assert r.answer == "The notice period is 30 days."
    assert [(d.doc_id, d.chunk_id, d.score) for d in r.retrieved_documents] == [
        ("contract-1", "c1-3", 0.91), ("contract-2", "c2-1", 0.40)]
    assert r.retrieved_documents[0].text == "notice period of 30 days"
    assert r.citations == ["contract-1"] and r.abstained is False
    assert r.latency_ms == 123.5 and r.metadata["latency_source"] == "application_reported"
    assert (r.token_usage.input, r.token_usage.output) == (400, 50)
    assert r.metadata["model"] == "demo-llm" and r.metadata["token_usage_reported"] is True
    assert r.simulated is False


def test_latency_falls_back_to_client_measurement_and_says_so(local_server):
    body = {"data": {"answer": "a", "sources": [], "citations": []}}
    local_server.handler = lambda rec: Reply(body=body, delay=0.05)
    r = make(local_server).execute_query("q")
    assert r.metadata["latency_source"] == "client_measured"
    assert r.latency_ms >= 40
    assert r.metadata["token_usage_reported"] is False and r.token_usage.total == 0
    assert r.abstained is False and r.retrieved_documents == []


@pytest.mark.parametrize("body,match", [
    ({"data": {}}, "no answer"),
    ({"data": {"answer": 5}}, "must be a string"),
    ({"data": {"answer": "a", "sources": "nope"}}, "must be a list"),
    ({"data": {"answer": "a", "sources": [{"content": "x"}]}}, "no id"),
    ({"data": {"answer": "a", "abstained": "yes"}}, "boolean"),
    ([1, 2], "no answer"),
])
def test_malformed_responses_raise_clear_errors(local_server, body, match):
    local_server.handler = lambda rec: Reply(body=body)
    with pytest.raises(AdapterError, match=match):
        make(local_server).execute_query("q")


def test_non_json_responses_rejected(local_server):
    local_server.handler = lambda rec: Reply(body="<html>hi</html>", content_type="text/html")
    with pytest.raises(AdapterError, match="expected a JSON response"):
        make(local_server).execute_query("q")
    local_server.handler = lambda rec: Reply(body="{not json")
    with pytest.raises(AdapterError, match="not valid JSON"):
        make(local_server).execute_query("q")
    local_server.handler = lambda rec: Reply(body='{"data": {"answer": NaN}}')
    with pytest.raises(AdapterError, match="not valid JSON"):
        make(local_server).execute_query("q")


def test_documents_are_truncated_to_the_configured_cap(local_server):
    many = {"data": {"answer": "a", "sources": [{"doc": f"d{i}", "content": "t", "sim": 1}
                                               for i in range(30)]}}
    local_server.handler = lambda rec: Reply(body=many)
    r = make(local_server, limits={"max_documents": 10}).execute_query("q")
    assert len(r.retrieved_documents) == 10
    assert any("truncated" in w for w in r.metadata["warnings"])


# --- status handling, retries, timeouts -------------------------------------------------


def test_transient_503_is_retried_with_backoff_then_succeeds(local_server):
    calls = {"n": 0}

    def handler(rec: Recorded) -> Reply:
        calls["n"] += 1
        return Reply(status=503, body={"e": "busy"}) if calls["n"] <= 2 else Reply(body=OK_BODY)

    local_server.handler = handler
    sleeps: list[float] = []
    ad = make(local_server, sleeps=sleeps,
              retries={"max_retries": 2, "backoff_seconds": 0.5, "backoff_multiplier": 3})
    assert ad.execute_query("q").answer
    assert len(local_server.requests) == 3
    assert sleeps == [0.5, 1.5]
    assert ad.get_execution_metadata()["attempts"] == 3


def test_retry_after_header_is_honoured_but_capped(local_server):
    calls = {"n": 0}

    def handler(rec: Recorded) -> Reply:
        calls["n"] += 1
        if calls["n"] == 1:
            return Reply(status=429, headers={"Retry-After": "999"}, body={})
        return Reply(body=OK_BODY)

    local_server.handler = handler
    sleeps: list[float] = []
    make(local_server, sleeps=sleeps, retries={"max_retries": 1, "backoff_seconds": 0.1,
                                                "max_backoff_seconds": 2}).execute_query("q")
    assert sleeps == [2.0]


def test_retries_are_exhausted_and_error_is_not_retryable(local_server):
    local_server.handler = lambda rec: Reply(status=503, body={})
    ad = make(local_server, retries={"max_retries": 2, "backoff_seconds": 0})
    with pytest.raises(AdapterError, match="HTTP 503") as ei:
        ad.execute_query("q")
    assert ei.value.retryable is False
    assert len(local_server.by_path("/api/v1/query")) == 3


def test_client_errors_are_not_retried_and_secret_is_scrubbed_from_message(local_server):
    local_server.handler = lambda rec: Reply(
        status=400, body={"error": "bad auth " + rec.headers.get("authorization", "")})
    ad = make(local_server)
    with pytest.raises(AdapterError) as ei:
        ad.execute_query("q")
    assert "HTTP 400" in str(ei.value) and SECRET not in str(ei.value)
    assert len(local_server.requests) == 1


def test_read_timeout_is_retried_then_reported(local_server):
    local_server.handler = lambda rec: Reply(body=OK_BODY, delay=0.6)
    ad = make(local_server, timeouts={"connect_seconds": 1, "read_seconds": 0.2,
                                      "total_seconds": 3},
              retries={"max_retries": 1, "backoff_seconds": 0})
    t0 = time.monotonic()
    with pytest.raises(AdapterError, match="timed out") as ei:
        ad.execute_query("q")
    assert time.monotonic() - t0 < 3
    assert ei.value.retryable is False and "gave up after 2 attempts" in str(ei.value)
    assert len(local_server.by_path("/api/v1/query")) == 2


def test_timeout_retry_can_be_disabled(local_server):
    local_server.handler = lambda rec: Reply(body=OK_BODY, delay=0.6)
    ad = make(local_server, timeouts={"connect_seconds": 1, "read_seconds": 0.2,
                                      "total_seconds": 3},
              retries={"max_retries": 3, "backoff_seconds": 0, "retry_on_timeout": False})
    with pytest.raises(AdapterError, match="timed out"):
        ad.execute_query("q")
    assert len(local_server.by_path("/api/v1/query")) == 1


def test_slow_drip_response_hits_total_deadline(local_server):
    payload = '{"data": {"answer": "' + "x" * 400 + '"}}'
    local_server.handler = lambda rec: Reply(body=payload, drip_interval=0.05, drip_chunk=8)
    ad = make(local_server, timeouts={"connect_seconds": 1, "read_seconds": 1, "total_seconds": 0.5},
              retries={"max_retries": 0})
    t0 = time.monotonic()
    with pytest.raises(AdapterError, match="timed out|deadline"):
        ad.execute_query("q")
    assert time.monotonic() - t0 < 2.5


def test_connection_refused_is_a_clear_error():
    srv = LocalServer().start()
    url = srv.url
    srv.stop()
    spec = BlackBoxConnectorSpec.model_validate(spec_dict(url, retries={"max_retries": 0}))
    ad = BlackBoxHTTPAdapter(spec, policy=LOCAL, secrets=ENV)
    ad.connect()
    with pytest.raises(AdapterError, match="could not connect"):
        ad.execute_query("q")


# --- size limits ------------------------------------------------------------------------


def test_request_size_limit_blocks_before_sending(local_server):
    local_server.handler = ok_handler
    ad = make(local_server, limits={"max_request_bytes": 200})
    with pytest.raises(AdapterError, match="above the 200-byte limit"):
        ad.execute_query("x" * 1000)
    assert local_server.by_path("/api/v1/query") == []


def test_response_size_limit_with_content_length(local_server):
    local_server.handler = lambda rec: Reply(body={"data": {"answer": "x" * 5000}})
    ad = make(local_server, limits={"max_response_bytes": 1000})
    with pytest.raises(AdapterError, match="1000-byte limit"):
        ad.execute_query("q")


def test_response_size_limit_without_content_length(local_server):
    local_server.handler = lambda rec: Reply(body={"data": {"answer": "x" * 5000}},
                                             no_content_length=True)
    ad = make(local_server, limits={"max_response_bytes": 1000})
    with pytest.raises(AdapterError, match="1000-byte limit"):
        ad.execute_query("q")


def test_compressed_responses_are_refused(local_server):
    local_server.handler = lambda rec: Reply(body=b"\x1f\x8b\x08", headers={"Content-Encoding": "gzip"})
    with pytest.raises(AdapterError, match="compressed"):
        make(local_server).execute_query("q")


# --- redirects / SSRF -------------------------------------------------------------------


def test_redirects_are_never_followed(local_server):
    target = LocalServer(lambda r: Reply(body=OK_BODY)).start()
    try:
        local_server.handler = lambda rec: Reply(status=302, headers={"Location": target.url + "/x"})
        with pytest.raises(AdapterError, match="redirect"):
            make(local_server).execute_query("q")
        assert target.requests == []
    finally:
        target.stop()


def test_redirect_to_cloud_metadata_is_not_followed(local_server):
    local_server.handler = lambda rec: Reply(
        status=307, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    with pytest.raises(AdapterError, match="redirect"):
        make(local_server).execute_query("q")
    assert len(local_server.requests) == 1


def test_default_policy_blocks_loopback_target_and_sends_nothing(local_server):
    local_server.handler = ok_handler
    ad = make(local_server, policy=EgressPolicy(allow_insecure_http=True), connect=False)
    with pytest.raises(AdapterError, match="loopback") as ei:
        ad.connect()
    assert getattr(ei.value, "code", "") == "ssrf_blocked"
    assert local_server.requests == []


def test_https_required_by_default():
    spec = BlackBoxConnectorSpec.model_validate(spec_dict("http://example.com"))
    ad = BlackBoxHTTPAdapter(spec, policy=EgressPolicy(), secrets=ENV,
                             resolver=lambda h, p: ["93.184.216.34"])
    with pytest.raises(AdapterError, match="https"):
        ad.connect()


def test_metadata_address_blocked_even_when_private_networks_allowed():
    spec = BlackBoxConnectorSpec.model_validate(spec_dict("http://169.254.169.254"))
    ad = BlackBoxHTTPAdapter(spec, policy=LOCAL, secrets=ENV)
    with pytest.raises(AdapterError, match="blocked"):
        ad.connect()


def test_connection_is_pinned_to_validated_ip_and_keeps_host_header(local_server):
    local_server.handler = ok_handler
    spec = BlackBoxConnectorSpec.model_validate(
        spec_dict(f"http://rag.example.test:{local_server.port}"))
    ad = BlackBoxHTTPAdapter(spec, policy=LOCAL, secrets=ENV,
                             resolver=lambda host, port: ["127.0.0.1"])
    ad.connect()
    ad.execute_query("q")
    (req,) = local_server.by_path("/api/v1/query")
    assert req.headers["host"] == f"rag.example.test:{local_server.port}"


def test_every_request_is_revalidated_so_dns_rebinding_to_metadata_is_blocked(local_server):
    local_server.handler = ok_handler
    answers = [["127.0.0.1"]]  # first resolution is fine, later ones point at the metadata IP

    def resolver(host: str, port: int) -> list[str]:
        return answers[0] if len(answers) == 1 else ["169.254.169.254"]

    spec = BlackBoxConnectorSpec.model_validate(
        spec_dict(f"http://rag.example.test:{local_server.port}"))
    ad = BlackBoxHTTPAdapter(spec, policy=LOCAL, secrets=ENV, resolver=resolver)
    ad.connect()
    ad.execute_query("first")
    answers.append(["x"])  # DNS now "changes"
    with pytest.raises(AdapterError, match="blocked"):
        ad.execute_query("second")
    assert len(local_server.by_path("/api/v1/query")) == 1


def test_environment_proxies_are_ignored(local_server, monkeypatch):
    local_server.handler = ok_handler
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    assert make(local_server).execute_query("q").answer


# --- health, capabilities, honesty ------------------------------------------------------


def test_health_check_variants(local_server):
    local_server.handler = ok_handler
    h = make(local_server).health_check()
    assert h.healthy and h.verified and "HTTP 200" in h.detail
    local_server.handler = lambda rec: Reply(status=500, body={})
    assert make(local_server).health_check().healthy is False
    h2 = make(local_server, health=None).health_check()
    assert h2.healthy and h2.verified is False and "NOT verified" in h2.detail


def test_capabilities_are_honest(local_server):
    local_server.handler = ok_handler
    c = make(local_server).get_capabilities()
    assert set(c.supported_parameters) == {"top_k", "retrieval_strategy", "bm25_weight", "chunk_size"}
    assert c.requires_reindex == ["chunk_size"]
    assert c.requires_infrastructure_change == ["embedding_model"]
    assert "temperature" in c.unsupported_parameters and "parent_chunk_size" in c.unsupported_parameters
    assert "embedding_model" not in c.unsupported_parameters
    assert "no parameter mapping" in c.unsupported_reasons["temperature"]
    assert any("re-index" in n for n in c.notes)


def test_unsupported_and_infrastructure_parameters_raise_instead_of_being_ignored(local_server):
    ad = make(local_server)
    with pytest.raises(UnsupportedParameterError, match="temperature"):
        ad.apply_configuration({"temperature": 0.1})
    with pytest.raises(UnsupportedParameterError, match="embedding_model"):
        ad.apply_configuration({"embedding_model": "sim-embed-large"})
    out = ad.validate_configuration({"temperature": 0.1})
    assert not out.valid and "temperature" in out.errors[0]
    with pytest.raises(AdapterError, match="invalid configuration"):
        ad.apply_configuration({"top_k": 99})
    assert ad.get_configuration()["top_k"] == 5  # failed apply leaves state untouched


def test_discovery_narrows_supported_parameters_and_reads_baseline(local_server):
    def handler(rec: Recorded) -> Reply:
        if rec.path == "/api/capabilities":
            return Reply(body={"caps": {"params": ["top_k", "retrieval_strategy", "bm25_weight"],
                                        "current": {"top_k": 7}}})
        return Reply(body=OK_BODY)

    local_server.handler = handler
    ad = make(local_server, discovery={"path": "/capabilities",
                                       "supported_parameters_path": "caps.params",
                                       "current_configuration_path": "caps.current"})
    c = ad.get_capabilities()
    assert "chunk_size" not in c.supported_parameters
    assert "chunk_size" in c.unsupported_parameters
    assert "capability discovery" in c.unsupported_reasons["chunk_size"] or \
        "discovery" in c.unsupported_reasons["chunk_size"]
    assert ad.get_configuration()["top_k"] == 7
    with pytest.raises(UnsupportedParameterError):
        ad.apply_configuration({"chunk_size": 400})
    ad.execute_query("q")
    assert "x-chunk-size" not in local_server.by_path("/api/v1/query")[0].headers


def test_discovery_failure_fails_connect(local_server):
    local_server.handler = lambda rec: Reply(status=404, body={})
    with pytest.raises(AdapterError, match="capability discovery"):
        make(local_server, discovery={"path": "/capabilities", "supported_parameters_path": "p"})


def test_execute_before_connect_is_an_error(local_server):
    with pytest.raises(AdapterError, match="not connected"):
        make(local_server, connect=False).execute_query("q")


# --- integration with the experiment runner and evaluators ------------------------------


def test_experiment_runner_evaluates_a_blackbox_application(local_server):
    from ragoptima.datasets.model import TestCase
    from ragoptima.evaluation.evaluators import PricingTable, default_evaluators
    from ragoptima.experiments.runner import ExperimentRunner

    local_server.handler = ok_handler
    ad = make(local_server)
    cases = [TestCase(id=f"t{i}", question=f"q{i}", expected_document_ids=["contract-1"],
                      expected_answer="The notice period is 30 days.") for i in range(3)]
    runner = ExperimentRunner(ad, default_evaluators(), PricingTable(), k=2)
    res = runner.run({"top_k": 4}, cases)
    assert not res.failed and res.aggregate.n_cases == 3
    assert res.aggregate.metrics["recall@k"] == 1.0
    assert res.aggregate.metrics["answer_correctness"] == 1.0
    assert res.config["top_k"] == 4
    assert len(local_server.by_path("/api/v1/query")) == 3
    assert not res.simulated
