"""Phase 3: dynamic parameter definitions, declarative constraints, subsets, import/export."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ragoptima.config.registry import (
    ConfigurationRegistry,
    Constraint,
    DeclarativeConstraint,
    ParameterDefinition,
    RegistryDefinition,
    default_registry,
)

P = ParameterDefinition


def _int(pid: str, **kw) -> ParameterDefinition:
    base = dict(id=pid, display_name=pid, category="custom", type="int", default=5,
                minimum=1, maximum=10, step=1)
    base.update(kw)
    return P(**base)


# --- definition self-consistency -------------------------------------------------------


def test_definition_default_must_be_valid_for_itself():
    with pytest.raises(ValidationError, match="default"):
        _int("x", default=50)
    with pytest.raises(ValidationError, match="default"):
        P(id="c", display_name="c", category="x", type="categorical", default="z",
          choices=("a", "b"))


def test_definition_rejects_inverted_range_and_bad_step():
    with pytest.raises(ValidationError, match="minimum"):
        _int("x", minimum=10, maximum=1, default=5)
    with pytest.raises(ValidationError, match="step"):
        _int("x", step=0)


def test_definition_rejects_bad_id():
    with pytest.raises(ValidationError, match="id"):
        _int("Not Valid!")


# --- registry integrity ----------------------------------------------------------------


def test_registry_rejects_dependency_cycles_and_self_dependency():
    a = _int("a", depends_on={"b": (1,)})
    b = _int("b", depends_on={"a": (1,)})
    with pytest.raises(ValueError, match="cycle"):
        ConfigurationRegistry([a, b])
    with pytest.raises(ValueError, match="itself"):
        ConfigurationRegistry([_int("a", depends_on={"a": (1,)})])


def test_registry_rejects_dependency_values_outside_dependency_domain():
    gate = P(id="gate", display_name="g", category="x", type="categorical", default="on",
             choices=("on", "off"))
    with pytest.raises(ValueError, match="not a valid value"):
        ConfigurationRegistry([gate, _int("a", depends_on={"gate": ("maybe",)})])


def test_dependents_and_dependency_graph():
    reg = default_registry()
    assert "bm25_weight" in reg.dependents("retrieval_strategy")
    assert reg.dependency_graph()["bm25_weight"] == {"retrieval_strategy": ["hybrid"]}
    assert reg.dependency_order()[0] in {p.id for p in reg.parameters if not p.depends_on}


def test_extend_adds_custom_parameters_and_rejects_collisions():
    reg = default_registry()
    ext = reg.extend([_int("my_knob")])
    assert "my_knob" in ext.defaults() and "my_knob" not in reg.defaults()
    with pytest.raises(ValueError, match="already defined"):
        reg.extend([_int("top_k")])


# --- declarative constraints -----------------------------------------------------------


def test_default_constraints_are_declarative_and_still_enforced():
    reg = default_registry()
    assert all(c.spec is not None for c in reg.constraints)
    bad = reg.validate({"chunk_size": 200, "chunk_overlap": 250})
    assert not bad.valid and any("overlap_lt_chunk_size" in e for e in bad.errors)


def test_declarative_constraint_with_when_clause():
    c = DeclarativeConstraint(id="c1", message="a<b when mode=x", kind="lt", left="a",
                              right_param="b", when={"mode": ("x",)})
    mode = P(id="mode", display_name="m", category="x", type="categorical", default="x",
             choices=("x", "y"))
    reg = ConfigurationRegistry([mode, _int("a", default=8), _int("b", default=5)],
                                [c.to_constraint()])
    assert not reg.validate({}).valid
    assert reg.validate({"mode": "y"}).valid  # constraint not applicable
    assert reg.validate({"a": 2}).valid


def test_declarative_constraint_rejects_unknown_operator_and_missing_rhs():
    with pytest.raises(ValidationError):
        DeclarativeConstraint(id="c", message="m", kind="exec", left="a", right_value=1)
    with pytest.raises(ValidationError, match="exactly one"):
        DeclarativeConstraint(id="c", message="m", kind="lt", left="a")


def test_constraint_referencing_unknown_parameter_is_rejected():
    c = DeclarativeConstraint(id="c", message="m", kind="lt", left="ghost", right_value=3)
    with pytest.raises(ValueError, match="unknown parameter"):
        ConfigurationRegistry([_int("a")], [c.to_constraint()])


# --- subsets (what a connector can actually configure) ---------------------------------


def test_subset_keeps_only_requested_parameters_and_applicable_constraints():
    reg = default_registry()
    sub = reg.subset(["chunk_size", "chunk_overlap", "top_k"])
    assert [p.id for p in sub.parameters] == ["chunk_size", "chunk_overlap", "top_k"]
    assert {c.id for c in sub.constraints} == {"overlap_lt_chunk_size"}
    assert not sub.validate({"chunk_size": 200, "chunk_overlap": 250}).valid


def test_subset_requires_dependency_closure():
    reg = default_registry()
    with pytest.raises(ValueError, match="reranker_candidate_pool.*reranker_enabled"):
        reg.subset(["reranker_candidate_pool", "top_k"])
    ok = reg.subset(["reranker_candidate_pool", "reranker_enabled", "top_k"])
    assert {c.id for c in ok.constraints} == {"top_k_le_candidate_pool"}


def test_subset_unknown_parameter():
    with pytest.raises(KeyError):
        default_registry().subset(["nope"])


# --- export / import -------------------------------------------------------------------


def test_registry_definition_json_roundtrip_preserves_behaviour():
    reg = default_registry()
    text = reg.to_definition().model_dump_json()
    back = ConfigurationRegistry.from_definition(RegistryDefinition.model_validate_json(text))
    assert back.defaults() == reg.defaults()
    assert back.dependency_graph() == reg.dependency_graph()
    assert not back.validate({"chunk_size": 200, "chunk_overlap": 250}).valid
    assert back.validate(back.defaults()).valid


def test_registry_definition_is_pure_data():
    data = json.loads(default_registry().to_definition().model_dump_json())
    assert {"parameters", "constraints"} <= set(data)
    assert all(set(c) >= {"id", "kind", "left"} for c in data["constraints"])


def test_python_constraints_are_reported_as_non_exportable():
    reg = ConfigurationRegistry([_int("a")], [Constraint(id="py", message="m", check=lambda v: True)])
    defn = reg.to_definition()
    assert defn.constraints == []
    assert defn.non_exportable_constraints == ["py"]
