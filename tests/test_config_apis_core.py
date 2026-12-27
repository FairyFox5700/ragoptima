"""Phase 3: capability-aware configuration validation, search-space analysis, JSON/YAML I/O."""

from __future__ import annotations

import pytest

from ragoptima.adapters.base import Capabilities
from ragoptima.config.io import (
    DocumentFormatError,
    dump_document,
    export_search_space,
    import_configuration_values,
    import_registry_definition,
    import_search_space,
    parse_document,
)
from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.config.validation import validate_configuration
from ragoptima.optimization.search_space import ParamRange, SearchSpace
from ragoptima.optimization.search_space_analysis import analyze_search_space


@pytest.fixture
def reg() -> ConfigurationRegistry:
    return default_registry()


def _caps(supported, unsupported=(), infra=(), reindex=(), reasons=None) -> Capabilities:
    return Capabilities(supported_parameters=list(supported),
                        unsupported_parameters=list(unsupported),
                        requires_reindex=list(reindex),
                        requires_infrastructure_change=list(infra),
                        unsupported_reasons=reasons or {})


# --- configuration validation report ---------------------------------------------------


def test_validation_report_for_valid_config_with_reindex_detection(reg):
    rep = validate_configuration(reg, {"chunk_size": 600, "top_k": 8})
    assert rep.valid and rep.errors == []
    assert rep.requires_reindex and rep.reindex_parameters == ["chunk_size"]
    assert rep.normalized["chunk_size"] == 600
    assert rep.changed_parameters["top_k"] == {"from": 5, "to": 8}


def test_validation_flags_inactive_parameters_as_warnings_and_normalizes_them(reg):
    rep = validate_configuration(reg, {"bm25_weight": 0.7})  # retrieval is dense
    assert rep.valid
    assert rep.inactive_parameters == ["bm25_weight"]
    assert rep.normalized["bm25_weight"] == 0.5
    assert any("bm25_weight" in w and "retrieval_strategy" in w for w in rep.warnings)


def test_validation_against_capabilities_rejects_unsupported_with_reason(reg):
    caps = _caps(["top_k"], unsupported=["reranker_enabled"],
                 reasons={"reranker_enabled": "application exposes no reranker switch"})
    rep = validate_configuration(reg, {"top_k": 7, "reranker_enabled": True}, caps)
    assert not rep.valid
    assert rep.unsupported_parameters == ["reranker_enabled"]
    assert any("reranker_enabled" in e and "no reranker switch" in e for e in rep.errors)


def test_validation_rejects_parameters_requiring_infrastructure_change(reg):
    caps = _caps(["top_k"], infra=["embedding_model"])
    rep = validate_configuration(reg, {"embedding_model": "sim-embed-large"}, caps)
    assert not rep.valid and any("infrastructure" in e for e in rep.errors)


def test_validation_rejects_known_but_undeclared_parameters(reg):
    rep = validate_configuration(reg, {"temperature": 0.3}, _caps(["top_k"]))
    assert not rep.valid and any("temperature" in e and "not declared" in e for e in rep.errors)


def test_validation_reports_constraint_and_type_errors(reg):
    assert not validate_configuration(reg, {"top_k": "x"}).valid
    rep = validate_configuration(reg, {"chunk_size": 200, "chunk_overlap": 250})
    assert not rep.valid and any("overlap_lt_chunk_size" in e for e in rep.errors)


# --- search-space analysis -------------------------------------------------------------


def test_analysis_of_valid_space_reports_dimensions_reindex_and_grid(reg):
    space = SearchSpace(parameters={"top_k": ParamRange(minimum=2, maximum=6),
                                    "chunk_size": ParamRange(minimum=400, maximum=800)},
                        grid_points=3)
    a = analyze_search_space(space, reg)
    assert a.valid and a.dimensions == 2
    assert a.reindex_parameters == ["chunk_size"]
    assert a.estimated_grid_size == 9
    assert any("re-index" in w.lower() for w in a.warnings)


def test_analysis_rejects_unsupported_and_infrastructure_parameters(reg):
    caps = _caps(["top_k", "chunk_size"], unsupported=["temperature"], infra=["embedding_model"])
    space = SearchSpace(parameters={"top_k": None, "temperature": None, "embedding_model": None})
    a = analyze_search_space(space, reg, caps)
    assert not a.valid
    assert any("temperature" in e and "not supported" in e for e in a.errors)
    assert any("embedding_model" in e and "infrastructure" in e for e in a.errors)


def test_analysis_warns_when_dependent_parameter_can_never_activate(reg):
    space = SearchSpace(parameters={"bm25_weight": None, "top_k": None})
    a = analyze_search_space(space, reg, base={"retrieval_strategy": "dense"})
    assert a.valid
    assert any("bm25_weight" in w and "never be active" in w for w in a.warnings)
    ok = analyze_search_space(SearchSpace(parameters={"bm25_weight": None,
                                                      "retrieval_strategy": None}), reg)
    assert not any("never be active" in w for w in ok.warnings)


def test_analysis_detects_range_without_any_valid_grid_value(reg):
    space = SearchSpace(parameters={"chunk_size": ParamRange(minimum=310, maximum=390)})
    a = analyze_search_space(space, reg)
    assert not a.valid and any("no valid value" in e for e in a.errors)


def test_analysis_flags_constant_domains_and_duplicate_choices(reg):
    bad = SearchSpace(parameters={"system_prompt_version": ParamRange(choices=["v1", "v1"])})
    a = analyze_search_space(bad, reg)
    assert not a.valid and any("duplicate" in e for e in a.errors)
    const = analyze_search_space(SearchSpace(parameters={"top_k": ParamRange(minimum=4, maximum=4)}),
                                 reg)
    assert const.valid and any("top_k" in w and "single value" in w for w in const.warnings)


def test_analysis_grid_size_none_when_exploding(reg):
    space = SearchSpace(parameters={p.id: None for p in reg.parameters}, grid_points=5,
                        max_grid_size=10)
    a = analyze_search_space(space, reg)
    assert a.estimated_grid_size is None and a.grid_note


# --- I/O -------------------------------------------------------------------------------


def test_search_space_json_and_yaml_roundtrip(reg):
    space = SearchSpace(parameters={"top_k": ParamRange(minimum=2, maximum=9), "temperature": None},
                        grid_points=4)
    for fmt in ("json", "yaml"):
        text = export_search_space(space, fmt, name="s1", description="d")
        name, desc, back = import_search_space(text, fmt)
        assert (name, desc) == ("s1", "d")
        assert back == space
    assert import_search_space(export_search_space(space, "yaml"), "auto")[2] == space


def test_import_search_space_accepts_bare_definition():
    _, _, sp = import_search_space('{"parameters": {"top_k": null}}', "json")
    assert list(sp.parameters) == ["top_k"]


def test_import_rejects_unknown_fields_and_bad_yaml():
    with pytest.raises(DocumentFormatError):
        import_search_space('{"parameters": {"top_k": {"minimum": 1, "evil": "x"}}}', "json")
    with pytest.raises(DocumentFormatError):
        parse_document("a: [unterminated", "yaml")
    with pytest.raises(DocumentFormatError):
        parse_document("- 1\n- 2", "yaml")  # top level must be a mapping


def test_yaml_python_tags_and_aliases_are_rejected():
    with pytest.raises(DocumentFormatError):
        parse_document("a: !!python/object/apply:os.system ['echo hi']", "yaml")
    with pytest.raises(DocumentFormatError, match="alias"):
        parse_document("a: &x [1,2]\nb: *x", "yaml")


def test_document_size_limit():
    with pytest.raises(DocumentFormatError, match="exceeds"):
        parse_document('{"a": "' + "x" * 200 + '"}', "json", max_bytes=100)


def test_import_configuration_values_accepts_snapshot_or_bare(reg):
    from ragoptima.config.snapshot import ConfigSnapshot

    snap = ConfigSnapshot.create(reg, {"top_k": 9})
    for text, fmt in ((snap.to_json(), "json"), (snap.to_yaml(), "yaml"),
                      (dump_document({"top_k": 9}, "yaml"), "yaml")):
        assert import_configuration_values(text, fmt)["top_k"] == 9


def test_registry_definition_import_validates_dependencies():
    text = dump_document(default_registry().to_definition().model_dump(mode="json"), "yaml")
    assert import_registry_definition(text, "yaml").defaults() == default_registry().defaults()
    bad = parse_document(text, "yaml")
    bad["parameters"][5]["depends_on"] = {"nonexistent": ["x"]}
    with pytest.raises(DocumentFormatError, match="nonexistent"):
        import_registry_definition(dump_document(bad, "json"), "json")
