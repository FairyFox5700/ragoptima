"""Slice 8: search space definition/validation/enumeration and Pareto utilities."""

import pytest

from ragoptima.analytics.pareto import dominates, pareto_front
from ragoptima.config.registry import default_registry
from ragoptima.optimization.objectives import Direction
from ragoptima.optimization.search_space import ParamRange, SearchSpace

MAX, MIN = Direction.MAXIMIZE, Direction.MINIMIZE


@pytest.fixture
def reg():
    return default_registry()


def test_valid_space_has_no_errors(reg):
    sp = SearchSpace(parameters={"top_k": None, "chunk_size": ParamRange(minimum=300, maximum=800)})
    assert sp.validate(reg) == []


def test_unknown_or_unsupported_parameters_are_rejected(reg):
    assert SearchSpace(parameters={"warp": None}).validate(reg)
    errs = SearchSpace(parameters={"top_k": None, "chunk_size": None}).validate(
        reg, supported={"top_k"})
    assert any("chunk_size" in e and "not supported" in e for e in errs)


def test_range_must_lie_within_registry_bounds_and_choices_be_valid(reg):
    assert SearchSpace(parameters={"top_k": ParamRange(minimum=1, maximum=500)}).validate(reg)
    assert SearchSpace(parameters={"retrieval_strategy": ParamRange(choices=["dense", "magic"])}).validate(reg)
    assert SearchSpace(parameters={"top_k": ParamRange(choices=[1, 2, 3])}).validate(reg) == []
    assert SearchSpace(parameters={"top_k": ParamRange(choices=[1, 99])}).validate(reg)


def test_range_with_min_above_max_is_rejected(reg):
    errs = SearchSpace(parameters={"top_k": ParamRange(minimum=9, maximum=3)}).validate(reg)
    assert errs


def test_domain_values_respect_step_grid_and_overrides(reg):
    sp = SearchSpace(parameters={"chunk_size": ParamRange(minimum=300, maximum=700)}, grid_points=3)
    assert sp.domain(reg, "chunk_size").grid_values() == [300, 500, 700]
    sp = SearchSpace(parameters={"retrieval_strategy": ParamRange(choices=["dense", "hybrid"])})
    assert sp.domain(reg, "retrieval_strategy").grid_values() == ["dense", "hybrid"]
    sp = SearchSpace(parameters={"reranker_enabled": None})
    assert sp.domain(reg, "reranker_enabled").grid_values() == [False, True]


def test_ordering_puts_controlling_parameters_before_dependents(reg):
    sp = SearchSpace(parameters={"bm25_weight": None, "retrieval_strategy": None,
                                 "reranker_candidate_pool": None, "reranker_enabled": None})
    order = sp.ordered_parameters(reg)
    assert order.index("retrieval_strategy") < order.index("bm25_weight")
    assert order.index("reranker_enabled") < order.index("reranker_candidate_pool")


def test_estimated_grid_size_counts_only_distinct_effective_configurations(reg):
    sp = SearchSpace(
        parameters={"retrieval_strategy": ParamRange(choices=["dense", "hybrid"]),
                    "bm25_weight": ParamRange(minimum=0.2, maximum=0.8)},
        grid_points=3,
    )
    # dense ignores bm25_weight => 1 (dense) + 3 (hybrid x 3 weights) = 4, not 6
    assert sp.estimate_grid_size(reg, reg.defaults()) == 4


def test_grid_enumeration_is_deduplicated_and_valid(reg):
    sp = SearchSpace(
        parameters={"chunk_size": ParamRange(minimum=200, maximum=300),
                    "chunk_overlap": ParamRange(minimum=0, maximum=300)},
        grid_points=3,
    )
    configs = sp.enumerate_grid(reg, reg.defaults())
    assert configs
    assert all(reg.validate(c).valid for c in configs)  # overlap >= size combos dropped
    keys = {tuple(sorted(c.items())) for c in configs}
    assert len(keys) == len(configs)


def test_grid_refuses_combinatorial_explosion(reg):
    sp = SearchSpace(parameters={"chunk_size": None, "chunk_overlap": None, "top_k": None,
                                 "temperature": None, "max_output_tokens": None}, grid_points=6,
                     max_grid_size=1000)
    with pytest.raises(ValueError, match="grid"):
        sp.enumerate_grid(reg, reg.defaults())


# --- Pareto ---------------------------------------------------------------------------------


def test_dominates_respects_directions():
    assert dominates([0.9, 100], [0.8, 200], [MAX, MIN])
    assert not dominates([0.9, 300], [0.8, 200], [MAX, MIN])  # trade-off
    assert not dominates([0.9, 100], [0.9, 100], [MAX, MIN])  # equal is not dominating


def test_pareto_front_returns_non_dominated_indices():
    pts = [[0.9, 300], [0.8, 100], [0.7, 400], [0.85, 200], [0.8, 150]]
    assert pareto_front(pts, [MAX, MIN]) == [0, 1, 3]


def test_pareto_front_edge_cases():
    assert pareto_front([], [MAX]) == []
    assert pareto_front([[1.0, 1.0], [1.0, 1.0]], [MAX, MAX]) == [0, 1]  # ties are both kept


def test_snapped_float_bounds_carry_no_floating_point_noise(reg):
    dom = SearchSpace(parameters={"temperature": ParamRange(minimum=0.0, maximum=0.6)}).domain(
        reg, "temperature")
    assert dom.high == 0.6 and dom.low == 0.0  # not 0.6000000000000001
    dom = SearchSpace(parameters={"bm25_weight": ParamRange(minimum=0.2, maximum=0.8)}).domain(
        reg, "bm25_weight")
    assert (dom.low, dom.high) == (0.2, 0.8)
