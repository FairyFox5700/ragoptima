"""Phase 2: declarative black-box connector spec validation (no network)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ragoptima.config.registry import ParameterDefinition, default_registry
from ragoptima.connectors.spec import BlackBoxConnectorSpec, SpecValidationError, build_registry


def base(**over):
    d = {
        "base_url": "https://rag.example.com/api",
        "request": {"path": "/query", "question_path": "q"},
        "response": {"answer_path": "answer"},
        "parameters": {"top_k": {"target": "body", "path": "k"}},
    }
    d.update(over)
    return d


def spec(**over) -> BlackBoxConnectorSpec:
    return BlackBoxConnectorSpec.model_validate(base(**over))


def test_minimal_spec_is_valid_and_builds_a_subset_registry():
    s = spec()
    reg = build_registry(s, default_registry())
    assert [p.id for p in reg.parameters] == ["top_k"]
    assert s.url_for("/x") == "https://rag.example.com/api/x"


@pytest.mark.parametrize("extra", [
    {"script": "print(1)"}, {"python": "import os"}, {"eval": "1+1"}, {"code": "x"},
    {"request": {"path": "/q", "template": "{{ __import__('os') }}"}},
    {"response": {"answer_path": "a", "transform": "lambda x: x"}},
])
def test_unknown_fields_are_rejected_so_no_code_hooks_can_exist(extra):
    with pytest.raises(ValidationError):
        spec(**extra)


@pytest.mark.parametrize("auth", [
    {"type": "bearer", "secret": "sk-live-123"},
    {"type": "bearer", "token": "sk-live-123"},
    {"type": "bearer", "secret_ref": "sk-live-123"},
    {"type": "bearer", "secret_ref": "file:/etc/passwd"},
    {"type": "bearer"},
    {"type": "none", "secret_ref": "env:X"},
    {"type": "basic", "secret_ref": "env:X"},
    {"type": "api_key_header", "secret_ref": "env:X", "header_name": "Host"},
])
def test_secret_values_and_bad_auth_are_rejected(auth):
    with pytest.raises(ValidationError):
        spec(auth=auth)


def test_secret_reference_is_accepted_and_value_never_stored():
    s = spec(auth={"type": "bearer", "secret_ref": "env:MY_KEY"})
    assert "MY_KEY" in s.model_dump_json() and s.auth.secret_ref == "env:MY_KEY"


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://x.com", "https://user:pw@x.com", "https://x.com/a?b=1",
    "https://x.com/#frag", "not a url", "", "https:///path", "https://x.com:0/",
])
def test_bad_base_urls_rejected(url):
    with pytest.raises(ValidationError):
        spec(base_url=url)


@pytest.mark.parametrize("path", ["query", "//evil.com/x", "/a/../b", "/a?b=1", "/a b", "/%2e%2e/x"])
def test_bad_request_paths_rejected(path):
    with pytest.raises(ValidationError):
        spec(request={"path": path, "question_path": "q"})


@pytest.mark.parametrize("name", ["Host", "Authorization", "content-length", "Cookie",
                                  "Transfer-Encoding", "Proxy-Authorization", "X bad"])
def test_forbidden_static_headers_rejected(name):
    with pytest.raises(ValidationError):
        spec(headers={name: "x"})


def test_header_value_injection_rejected():
    with pytest.raises(ValidationError):
        spec(headers={"X-A": "ok\r\nX-Evil: 1"})


def test_get_requests_cannot_have_body_template_or_body_parameters():
    with pytest.raises(ValidationError):
        spec(request={"method": "GET", "path": "/q", "question_path": "q",
                      "body_template": {"a": 1}})
    s = spec(request={"method": "GET", "path": "/q", "question_path": "q"},
             parameters={"top_k": {"target": "body", "path": "k"}})
    with pytest.raises(SpecValidationError, match="GET requests have no body"):
        build_registry(s, default_registry())


def test_bad_paths_in_mappings_rejected():
    for resp in ({"answer_path": "a[b]"}, {"answer_path": "__import__('os')"},
                 {"answer_path": "a", "documents_path": "x..y"}):
        with pytest.raises(ValidationError):
            spec(response=resp)
    with pytest.raises(ValidationError):
        spec(parameters={"top_k": {"target": "body", "path": "k[*]"}})


def test_unknown_parameter_mapping_rejected():
    with pytest.raises(SpecValidationError, match="ghost"):
        build_registry(spec(parameters={"ghost": {"path": "g"}}), default_registry())


def test_dependency_closure_enforced():
    s = spec(parameters={"reranker_candidate_pool": {"path": "pool"}})
    with pytest.raises(SpecValidationError, match="reranker_enabled"):
        build_registry(s, default_registry())
    ok = spec(parameters={"reranker_candidate_pool": {"path": "pool"},
                          "reranker_enabled": {"path": "rr"}})
    assert {p.id for p in build_registry(ok, default_registry()).parameters} == {
        "reranker_candidate_pool", "reranker_enabled"}


def test_two_parameters_cannot_write_the_same_field_or_the_question_field():
    s = spec(parameters={"top_k": {"path": "k"}, "temperature": {"path": "k"}})
    with pytest.raises(SpecValidationError, match="same body field"):
        build_registry(s, default_registry())
    s2 = spec(parameters={"top_k": {"path": "q"}})
    with pytest.raises(SpecValidationError, match="the question"):
        build_registry(s2, default_registry())


def test_value_map_must_cover_all_choices_and_only_valid_ones():
    s = spec(parameters={"retrieval_strategy": {"path": "m", "value_map": {"dense": "v"}}})
    with pytest.raises(SpecValidationError, match="no mapping for"):
        build_registry(s, default_registry())
    s2 = spec(parameters={"retrieval_strategy": {"path": "m", "value_map": {
        "dense": "a", "sparse": "b", "hybrid": "c", "multi_query": "d", "quantum": "e"}}})
    with pytest.raises(SpecValidationError, match="quantum"):
        build_registry(s2, default_registry())
    s3 = spec(parameters={"top_k": {"path": "k", "value_map": {"5": "five"}}})
    with pytest.raises(SpecValidationError, match="only supported for categorical"):
        build_registry(s3, default_registry())


def test_infrastructure_parameters_are_not_tunable_but_known():
    s = spec(parameters={"top_k": {"path": "k"},
                         "embedding_model": {"path": "e", "mode": "infrastructure"}})
    assert s.infrastructure_ids() == ["embedding_model"]
    reg = build_registry(s, default_registry())
    assert [p.id for p in reg.parameters] == ["top_k"]


def test_custom_parameters_extend_the_registry_and_cannot_shadow_builtins():
    knob = ParameterDefinition(id="fanout", display_name="Fan-out", category="retrieval",
                               type="int", default=3, minimum=1, maximum=9, step=1)
    s = spec(custom_parameters=[knob.model_dump(mode="json")],
             parameters={"fanout": {"path": "fan"}}, baseline_configuration={"fanout": 4})
    reg = build_registry(s, default_registry())
    assert reg.defaults() == {"fanout": 3}
    shadow = spec(custom_parameters=[{**knob.model_dump(mode="json"), "id": "top_k"}])
    with pytest.raises(SpecValidationError, match="already defined"):
        build_registry(shadow, default_registry())


def test_baseline_configuration_validated_against_supported_registry():
    with pytest.raises(SpecValidationError, match="baseline_configuration"):
        build_registry(spec(baseline_configuration={"top_k": 500}), default_registry())
    with pytest.raises(SpecValidationError, match="not configurable"):
        build_registry(spec(baseline_configuration={"temperature": 0.1}), default_registry())


def test_limits_and_timeouts_are_bounded():
    for over in ({"timeouts": {"connect_seconds": 0}}, {"timeouts": {"read_seconds": 9999}},
                 {"retries": {"max_retries": 50}}, {"retries": {"retry_on_status": [200]}},
                 {"limits": {"max_request_bytes": 10**9}}, {"limits": {"max_documents": 0}}):
        with pytest.raises(ValidationError):
            spec(**over)


def test_discovery_requires_a_mapping():
    with pytest.raises(ValidationError):
        spec(discovery={"path": "/caps"})
    assert spec(discovery={"path": "/caps", "supported_parameters_path": "p"}).discovery


def test_spec_json_roundtrip():
    s = spec(auth={"type": "bearer", "secret_ref": "env:K"}, headers={"X-T": "a"})
    assert BlackBoxConnectorSpec.model_validate_json(s.model_dump_json()) == s
