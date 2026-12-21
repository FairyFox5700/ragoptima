"""Slice 7: objectives, normalization, constraints, presets."""

import pytest
from pydantic import ValidationError

from ragoptima.optimization.objectives import (
    Constraint,
    Direction,
    Objective,
    ObjectiveSet,
    preset,
)


def test_normalization_maps_to_unit_interval_oriented_higher_is_better():
    maxi = Objective(metric="answer_correctness", direction=Direction.MAXIMIZE, lower=0, upper=1)
    mini = Objective(metric="p95_latency_ms", direction=Direction.MINIMIZE, lower=500, upper=4500)
    assert maxi.normalize(0.25) == pytest.approx(0.25)
    assert mini.normalize(500) == pytest.approx(1.0)
    assert mini.normalize(4500) == pytest.approx(0.0)
    assert mini.normalize(2500) == pytest.approx(0.5)


def test_normalization_clips_out_of_range_values():
    mini = Objective(metric="cost_per_query", direction=Direction.MINIMIZE, lower=0, upper=0.01)
    assert mini.normalize(0.05) == 0.0
    assert mini.normalize(-1) == 1.0


def test_missing_metric_is_treated_as_worst_case():
    o = Objective(metric="citation_accuracy", direction=Direction.MAXIMIZE, lower=0, upper=1)
    assert o.normalize(None) == 0.0
    o = Objective(metric="cost_per_query", direction=Direction.MINIMIZE, lower=0, upper=1)
    assert o.normalize(None) == 0.0


def test_objective_rejects_degenerate_range_and_bad_weight():
    with pytest.raises(ValidationError):
        Objective(metric="m", direction=Direction.MAXIMIZE, lower=1, upper=1)
    with pytest.raises(ValidationError):
        Objective(metric="m", direction=Direction.MAXIMIZE, lower=0, upper=1, weight=0)


def test_scalar_score_is_weighted_mean_of_normalized_objectives():
    s = ObjectiveSet(objectives=[
        Objective(metric="a", direction=Direction.MAXIMIZE, lower=0, upper=1, weight=3),
        Objective(metric="b", direction=Direction.MINIMIZE, lower=0, upper=10, weight=1),
    ])
    assert s.scalar_score({"a": 0.8, "b": 5.0}) == pytest.approx((3 * 0.8 + 1 * 0.5) / 4)


def test_objective_vector_is_raw_values_in_declared_order_with_directions():
    s = ObjectiveSet(objectives=[
        Objective(metric="a", direction=Direction.MAXIMIZE, lower=0, upper=1),
        Objective(metric="b", direction=Direction.MINIMIZE, lower=0, upper=10),
    ])
    assert s.directions == [Direction.MAXIMIZE, Direction.MINIMIZE]
    assert s.vector({"a": 0.8, "b": 5.0}) == [0.8, 5.0]
    # missing metrics fall back to the worst bound so optimizers still get a finite value
    assert s.vector({"a": None, "b": None}) == [0.0, 10.0]


def test_duplicate_objective_metrics_rejected():
    o = Objective(metric="a", direction=Direction.MAXIMIZE, lower=0, upper=1)
    with pytest.raises(ValidationError):
        ObjectiveSet(objectives=[o, o])
    with pytest.raises(ValidationError):
        ObjectiveSet(objectives=[])


def test_constraints_report_violations_and_margins():
    cs = [
        Constraint(metric="hallucination_rate", op="<=", threshold=0.05),
        Constraint(metric="answer_correctness", op=">=", threshold=0.85),
    ]
    s = ObjectiveSet(
        objectives=[Objective(metric="answer_correctness", direction=Direction.MAXIMIZE, lower=0, upper=1)],
        constraints=cs,
    )
    ok = s.check_constraints({"hallucination_rate": 0.01, "answer_correctness": 0.9})
    assert ok.feasible and ok.violations == [] and all(v <= 0 for v in ok.margins)
    bad = s.check_constraints({"hallucination_rate": 0.2, "answer_correctness": 0.9})
    assert not bad.feasible
    assert "hallucination_rate" in bad.violations[0]
    assert bad.margins[0] == pytest.approx(0.15)  # > 0 means violated, by how much
    missing = s.check_constraints({"hallucination_rate": None, "answer_correctness": 0.9})
    assert not missing.feasible  # unknown is not assumed to pass


def test_presets_cover_three_modes_and_explain_themselves():
    q, c, b = preset("quality_first"), preset("cost_efficiency"), preset("balanced")
    for p in (q, c, b):
        assert p.objectives and p.explanation
    wq = {o.metric: o.weight for o in q.objectives}
    wc = {o.metric: o.weight for o in c.objectives}
    assert wq["answer_correctness"] > wc["answer_correctness"]
    assert wc["cost_per_query"] > wq.get("cost_per_query", 0)
    with pytest.raises(ValueError):
        preset("nope")
