"""Slice 2: configuration registry, validation, constraints, immutable snapshots."""

import pytest
from pydantic import ValidationError

from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.config.snapshot import ConfigSnapshot


@pytest.fixture
def reg() -> ConfigurationRegistry:
    return default_registry()


def test_defaults_match_spec_demo_baseline(reg):
    d = reg.defaults()
    assert d["chunk_size"] == 1000
    assert d["chunk_overlap"] == 100
    assert d["retrieval_strategy"] == "dense"
    assert d["top_k"] == 5
    assert d["reranker_enabled"] is False
    assert d["temperature"] == 0.2


def test_valid_defaults(reg):
    result = reg.validate(reg.defaults())
    assert result.valid, result.errors


def test_unknown_parameter_rejected(reg):
    result = reg.validate({**reg.defaults(), "nonexistent": 1})
    assert not result.valid
    assert any("nonexistent" in e for e in result.errors)


def test_out_of_range_and_wrong_type_rejected(reg):
    assert not reg.validate({**reg.defaults(), "chunk_size": 50}).valid
    assert not reg.validate({**reg.defaults(), "chunk_size": 1050}).valid  # step 100 from 200
    assert not reg.validate({**reg.defaults(), "chunk_size": "big"}).valid
    assert not reg.validate({**reg.defaults(), "reranker_enabled": "yes"}).valid
    assert not reg.validate({**reg.defaults(), "top_k": True}).valid  # bool is not an int here


def test_unsupported_categorical_rejected(reg):
    result = reg.validate({**reg.defaults(), "retrieval_strategy": "quantum"})
    assert not result.valid


def test_overlap_must_be_smaller_than_chunk_size(reg):
    result = reg.validate({**reg.defaults(), "chunk_size": 200, "chunk_overlap": 250})
    assert not result.valid
    assert any("chunk_overlap" in e and "chunk_size" in e for e in result.errors)


def test_top_k_must_not_exceed_candidate_pool_when_reranking(reg):
    bad = {**reg.defaults(), "reranker_enabled": True, "reranker_candidate_pool": 10, "top_k": 15}
    assert not reg.validate(bad).valid
    ok = {**reg.defaults(), "reranker_enabled": True, "reranker_candidate_pool": 30, "top_k": 15}
    assert reg.validate(ok).valid


def test_inactive_parameters_are_normalized_to_defaults(reg):
    # bm25_weight is only meaningful for hybrid retrieval; with dense it is reset to default
    values = {**reg.defaults(), "retrieval_strategy": "dense", "bm25_weight": 0.9}
    norm = reg.normalize(values)
    assert norm["bm25_weight"] == reg.get("bm25_weight").default
    values = {**reg.defaults(), "retrieval_strategy": "hybrid", "bm25_weight": 0.9}
    assert reg.normalize(values)["bm25_weight"] == 0.9


def test_missing_values_filled_from_defaults(reg):
    assert reg.normalize({"top_k": 8})["chunk_size"] == 1000


def test_reindex_detection(reg):
    base = reg.defaults()
    assert reg.requires_reindex(base, {**base, "chunk_size": 500})
    assert not reg.requires_reindex(base, {**base, "top_k": 9})


def test_snapshot_is_immutable_and_hashed(reg):
    snap = ConfigSnapshot.create(reg, reg.defaults(), description="baseline")
    with pytest.raises((TypeError, ValidationError)):
        snap.values["top_k"] = 99  # type: ignore[index]
    with pytest.raises(ValidationError):
        snap.version = 7  # type: ignore[misc]
    assert len(snap.hash) == 64
    again = ConfigSnapshot.create(reg, reg.defaults(), description="other text")
    assert again.hash == snap.hash  # hash depends on values only


def test_snapshot_derive_creates_new_version_with_parent(reg):
    base = ConfigSnapshot.create(reg, reg.defaults(), description="baseline")
    child = base.derive(reg, {"top_k": 8}, description="more context")
    assert base.values["top_k"] == 5  # parent untouched
    assert child.values["top_k"] == 8
    assert child.parent_id == base.config_id
    assert child.version == base.version + 1
    assert child.hash != base.hash


def test_snapshot_rejects_invalid_values(reg):
    with pytest.raises(ValueError, match="chunk_overlap"):
        ConfigSnapshot.create(reg, {**reg.defaults(), "chunk_size": 200, "chunk_overlap": 250})


def test_snapshot_json_and_yaml_roundtrip(reg):
    snap = ConfigSnapshot.create(reg, {**reg.defaults(), "top_k": 7}, description="x")
    assert ConfigSnapshot.from_json(snap.to_json()).hash == snap.hash
    restored = ConfigSnapshot.from_yaml(snap.to_yaml())
    assert restored.hash == snap.hash
    assert restored.config_id == snap.config_id
    assert restored.values["top_k"] == 7
