"""Phase 7: experiment comparison with paired bootstrap CIs (Holm-adjusted, effect sizes)."""

from __future__ import annotations

import numpy as np
import pytest

from ragoptima.analytics.comparison import compare_runs
from ragoptima.analytics.experiments import compare_experiments
from ragoptima.evaluation.aggregate import aggregate
from ragoptima.evaluation.evaluators import CaseEvaluation


def cases(values: dict[str, list[float | None]], prefix: str = "c") -> list[CaseEvaluation]:
    n = len(next(iter(values.values())))
    return [CaseEvaluation(case_id=f"{prefix}{i}", metrics={k: v[i] for k, v in values.items()})
            for i in range(n)]


def evaluation(eid, case_evals, partition="validation", kind="validation", config_id="cfg"):
    return {"id": eid, "kind": kind, "partition": partition, "config_id": config_id,
            "study_id": None, "aggregate": aggregate(case_evals), "case_evaluations": case_evals,
            "cost": 0.0, "simulated": True}


def synth(n=80, seed=0, shift=0.1, cost_shift=0.0, extra_null=0):
    rng = np.random.default_rng(seed)
    base_q = rng.uniform(0.3, 0.8, n)
    vals_b = {"answer_correctness": list(base_q), "latency_ms": list(rng.normal(1000, 50, n)),
              "cost": list(np.full(n, 0.002))}
    vals_c = {"answer_correctness": list(np.clip(base_q + shift + rng.normal(0, 0.05, n), 0, 1)),
              "latency_ms": list(vals_b["latency_ms"] + rng.normal(0, 50, n)),
              "cost": list(np.full(n, 0.002 + cost_shift))}
    for k in range(extra_null):
        z = rng.normal(0, 1, n)
        vals_b[f"null{k}"] = list(z)
        vals_c[f"null{k}"] = list(z + rng.normal(0, 0.2, n))
    return cases(vals_b), cases(vals_c)


def test_paired_bootstrap_ci_covers_the_true_shift_and_reports_effect_size():
    b, c = synth(shift=0.1)
    m = compare_runs(b, c, seed=1)["answer_correctness"]
    assert m.ci_low < 0.1 < m.ci_high and m.significant and m.significant_adjusted
    assert m.p_value < 0.01 and m.effect_size > 1.0 and m.outcome == "better"
    assert m.confidence_level == 0.95


def test_direction_awareness_marks_a_cost_increase_as_worse():
    b, c = synth(shift=0.0, cost_shift=0.001)
    m = compare_runs(b, c, seed=1)["cost"]
    assert m.significant_adjusted and m.outcome == "worse" and m.delta == pytest.approx(0.001)


def test_holm_correction_stops_many_metrics_from_producing_false_discoveries():
    b, c = synth(shift=0.1, extra_null=25)
    res = compare_runs(b, c, seed=2)
    raw_false = [k for k, m in res.items() if k.startswith("null") and m.significant]
    adj_false = [k for k, m in res.items() if k.startswith("null") and m.significant_adjusted]
    assert len(adj_false) <= len(raw_false)
    assert adj_false == []  # nulls stay null after family-wise correction
    assert res["answer_correctness"].significant_adjusted  # the real effect survives


def test_identical_runs_have_no_difference():
    b, _ = synth()
    m = compare_runs(b, b, seed=1)["answer_correctness"]
    assert m.delta == 0 and m.p_value == 1.0 and m.outcome == "no_clear_difference"
    assert not m.significant_adjusted


def test_small_samples_are_insufficient_not_significant():
    b, c = synth(n=8)
    m = compare_runs(b, c, seed=1, min_pairs=20)["answer_correctness"]
    assert m.outcome == "insufficient_data" and not m.significant_adjusted


# ------------------------------------------------------------------------------ experiments
def test_experiment_comparison_end_to_end_with_config_diff_and_regressions():
    b, c = synth(shift=0.1, cost_shift=0.002)
    cmp = compare_experiments(
        evaluation("e1", b, config_id="A"), evaluation("e2", c, config_id="B"),
        baseline_config={"top_k": 5, "reranker_enabled": False},
        candidate_config={"top_k": 8, "reranker_enabled": False}, seed=3)
    assert cmp.config_diff == {"top_k": {"baseline": 5, "candidate": 8}}
    assert cmp.n_paired == 80 and cmp.n_unpaired_baseline == cmp.n_unpaired_candidate == 0
    assert cmp.partition == "validation"
    assert cmp.metrics["answer_correctness"].outcome == "better"
    assert cmp.metrics["cost"].outcome == "worse"
    assert cmp.aggregate_delta["answer_correctness"]["delta"] == pytest.approx(
        cmp.metrics["answer_correctness"].delta, abs=1e-9)
    assert cmp.summary and "paired" in cmp.summary.lower()
    assert cmp.caveats and any("independent" in c.lower() for c in cmp.caveats)
    assert cmp.model_dump(mode="json")["baseline_evaluation_id"] == "e1"


def test_experiment_comparison_is_deterministic():
    b, c = synth(seed=3)
    args = (evaluation("e1", b), evaluation("e2", c))
    a1 = compare_experiments(*args, seed=5).model_dump(mode="json")
    a2 = compare_experiments(*args, seed=5).model_dump(mode="json")
    assert a1 == a2


def test_evaluations_on_different_partitions_cannot_be_compared():
    b, c = synth()
    with pytest.raises(ValueError, match="partition"):
        compare_experiments(evaluation("e1", b, partition="train"),
                            evaluation("e2", c, partition="holdout"))


def test_comparing_an_evaluation_with_itself_is_refused():
    b, _ = synth()
    with pytest.raises(ValueError, match="same evaluation"):
        compare_experiments(evaluation("e1", b), evaluation("e1", b))


def test_no_overlap_means_no_paired_comparison():
    b, _ = synth()
    other = cases({"answer_correctness": [0.5] * 40}, prefix="zz")
    with pytest.raises(ValueError, match="no paired"):
        compare_experiments(evaluation("e1", b), evaluation("e2", other))


def test_unpaired_cases_and_small_overlap_are_reported():
    b, c = synth(n=80)
    c = c[:50]  # candidate evaluated fewer cases
    cmp = compare_experiments(evaluation("e1", b), evaluation("e2", c), seed=1)
    assert cmp.n_paired == 50 and cmp.n_unpaired_baseline == 30
    assert any("unpaired" in w for w in cmp.warnings)
    tiny = compare_experiments(evaluation("e1", b[:6]), evaluation("e2", c[:6]), seed=1)
    assert tiny.confidence == "insufficient"
    assert any("fewer than" in w for w in tiny.warnings)
