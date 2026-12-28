"""Phase 7: Pareto frontier and deterministic trade-off explanations."""

from __future__ import annotations

import pytest

from ragoptima.analytics.pareto import dominates, pareto_front
from ragoptima.analytics.tradeoffs import analyze_tradeoffs
from ragoptima.analytics.trial_table import build_trial_table
from ragoptima.optimization.objectives import Direction, Objective, ObjectiveSet
from tests.landscapes import REG, driver_landscape, make_trials

OBJ = ObjectiveSet(objectives=[
    Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=1),
    Objective(metric="cost", direction=Direction.MINIMIZE, lower=0, upper=0.015)])


@pytest.fixture(scope="module")
def table():
    return build_trial_table(make_trials(driver_landscape, n=120, seed=2), REG, "score")


@pytest.fixture(scope="module")
def report(table):
    return analyze_tradeoffs(table, OBJ)


def brute_front(table):
    vecs = [OBJ.vector(m) for m in table.metrics]
    return {table.trial_ids[i] for i in pareto_front(vecs, OBJ.directions)}


def test_front_matches_a_brute_force_pareto_computation(table, report):
    ids = {p.trial_id for p in report.front} | {t for p in report.front for t in p.tied_trial_ids}
    assert ids == brute_front(table)
    assert report.n_candidates == table.n and report.n_dominated == table.n - len(ids)
    assert len(report.front) >= 3


def test_front_points_are_mutually_non_dominated_and_sorted_along_the_first_objective(report):
    vecs = [[p.values["quality"], p.values["cost"]] for p in report.front]
    for i, a in enumerate(vecs):
        for j, b in enumerate(vecs):
            assert i == j or not dominates(a, b, OBJ.directions)
    qs = [p.values["quality"] for p in report.front]
    assert qs == sorted(qs)


def test_extremes_and_knee_are_correct(table, report):
    by_id = {tid: m for tid, m in zip(table.trial_ids, table.metrics, strict=True)}
    best_q = max(by_id, key=lambda t: (by_id[t]["quality"], -t))
    best_c = min(by_id, key=lambda t: (by_id[t]["cost"], t))
    assert by_id[report.extremes["quality"]]["quality"] == by_id[best_q]["quality"]
    assert by_id[report.extremes["cost"]]["cost"] == by_id[best_c]["cost"]
    knee = {p.trial_id: p for p in report.front}[report.knee_trial_id]
    assert knee.is_knee and sum(p.is_knee for p in report.front) == 1

    def dist(m):
        return sum((1 - o.normalize(m[o.metric])) ** 2 for o in OBJ.objectives) ** 0.5
    best_dist = min(dist(by_id[p.trial_id]) for p in report.front)
    assert dist(by_id[report.knee_trial_id]) == pytest.approx(best_dist)


def test_steps_quantify_the_marginal_trade_between_adjacent_front_points(report):
    assert report.steps
    for s in report.steps:
        assert s.delta["quality"] > 0 and s.delta["cost"] > 0  # more quality costs more here
        assert s.rate is not None and s.rate > 0
        assert str(s.from_trial) in s.text and str(s.to_trial) in s.text
        assert "quality" in s.text and "cost" in s.text


def test_dominated_trials_are_explained_by_a_real_dominator(table, report):
    by_id = {tid: m for tid, m in zip(table.trial_ids, table.metrics, strict=True)}
    assert report.dominated_explanations
    for tid, ex in report.dominated_explanations.items():
        assert dominates(OBJ.vector(by_id[ex.dominated_by]), OBJ.vector(by_id[tid]), OBJ.directions)
        assert f"{tid}" in ex.text and f"{ex.dominated_by}" in ex.text


def test_explanation_names_extremes_and_states_the_non_causal_limits(report):
    text = report.explanation
    assert "trade-off" in text.lower() and "quality" in text and "cost" in text
    assert any("sampled trials" in c for c in report.caveats)
    assert any("normaliz" in c.lower() for c in report.caveats)


def test_infeasible_and_partial_trials_never_enter_the_front():
    trials = make_trials(driver_landscape, n=60, seed=3)
    best = max(trials, key=lambda t: t["metrics"]["quality"])
    best["feasible"] = False
    t = build_trial_table(trials, REG, "score")
    rep = analyze_tradeoffs(t, OBJ)
    assert best["number"] not in {p.trial_id for p in rep.front}
    assert rep.n_excluded_infeasible == 1


def test_no_tradeoff_when_one_configuration_wins_every_objective():
    def free_lunch(cfg):
        return {"quality": 0.5 + 0.02 * cfg["top_k"], "cost": 0.01 - 0.0003 * cfg["top_k"]}
    t = build_trial_table(make_trials(free_lunch, n=40, seed=1), REG, "score")
    rep = analyze_tradeoffs(t, OBJ)
    assert len(rep.front) == 1 and rep.steps == []
    assert "no trade-off" in rep.explanation.lower()


def test_needs_at_least_two_feasible_trials_and_two_objectives():
    t = build_trial_table(make_trials(driver_landscape, n=1, seed=1), REG, "score")
    assert analyze_tradeoffs(t, OBJ).insufficient_data
    single = ObjectiveSet(objectives=[OBJ.objectives[0]])
    t2 = build_trial_table(make_trials(driver_landscape, n=20, seed=1), REG, "score")
    rep = analyze_tradeoffs(t2, single)
    assert rep.insufficient_data and any("two objectives" in w for w in rep.warnings)


def test_three_or_more_objectives_skip_pairwise_steps_and_say_why(table):
    three = ObjectiveSet(objectives=[
        *OBJ.objectives,
        Objective(metric="latency", direction=Direction.MINIMIZE, lower=0, upper=2000)])
    rep = analyze_tradeoffs(table, three)
    assert rep.steps == [] and any("only for two" in w for w in rep.warnings)
    assert "quality, cost and latency" in rep.explanation


def test_report_is_deterministic(table):
    a = analyze_tradeoffs(table, OBJ).model_dump(mode="json")
    assert a == analyze_tradeoffs(table, OBJ).model_dump(mode="json")
