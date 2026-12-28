"""Slice 9: optimization engines behind one interface (random, grid, TPE, NSGA-II).

Engines are exercised on a cheap analytic landscape over the real configuration registry so the
algorithm behaviour is tested independently from the (slower) synthetic RAG pipeline.
"""

import statistics

import pytest

from ragoptima.config.registry import default_registry
from ragoptima.optimization.budget import Budget, StopReason
from ragoptima.optimization.engine import (
    Algorithm,
    GridEngine,
    OptimizationEngine,
    OptunaEngine,
    create_engine,
)
from ragoptima.optimization.objectives import (
    Constraint,
    Direction,
    Objective,
    ObjectiveSet,
)
from ragoptima.optimization.search_space import ParamRange, SearchSpace

REG = default_registry()
BASE = REG.defaults()


def landscape(cfg) -> dict[str, float]:
    """Known landscape: best near chunk_size=500, top_k=6, hybrid retrieval, reranker on."""
    q = 1.0
    q -= abs(cfg["chunk_size"] - 500) / 2000
    q -= abs(cfg["top_k"] - 6) / 40
    q -= 0.0 if cfg["retrieval_strategy"] == "hybrid" else 0.12
    q -= 0.0 if cfg["reranker_enabled"] else 0.08
    cost = 0.001 * cfg["top_k"] + (0.002 if cfg["reranker_enabled"] else 0.0)
    return {"quality": q, "cost": cost}


SPACE = SearchSpace(parameters={
    "chunk_size": None, "top_k": None, "retrieval_strategy": None, "reranker_enabled": None,
    "chunk_overlap": ParamRange(minimum=0, maximum=100),
})
SINGLE = ObjectiveSet(objectives=[
    Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=1)])
MULTI = ObjectiveSet(objectives=[
    Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=1),
    Objective(metric="cost", direction=Direction.MINIMIZE, lower=0, upper=0.03)])


def drive(engine: OptimizationEngine, fn=landscape) -> int:
    n = 0
    while engine.should_stop() is None:
        s = engine.suggest_trial()
        if s is None:
            break
        metrics = s.cached_metrics if s.cached_metrics is not None else fn(s.config)
        engine.record_result(s.trial_id, metrics, cost=0.0)
        n += 1
    return n


def make(algo, objectives=SINGLE, trials=20, seed=1, storage=None, name="t", space=SPACE,
         **budget):
    return create_engine(
        algo, registry=REG, space=space, base_config=BASE, objectives=objectives,
        budget=Budget(max_trials=trials, **budget), seed=seed, storage_url=storage,
        study_name=name,
    )


@pytest.mark.parametrize("algo", [Algorithm.RANDOM, Algorithm.GRID, Algorithm.TPE, Algorithm.NSGA2])
def test_all_algorithms_share_one_interface(algo):
    objs = MULTI if algo == Algorithm.NSGA2 else SINGLE
    sp = SearchSpace(parameters={"top_k": None, "retrieval_strategy": None},
                     grid_points=3) if algo == Algorithm.GRID else SPACE
    e = make(algo, objs, trials=6, space=sp)
    assert isinstance(e, OptimizationEngine)
    e.initialize()
    assert drive(e) > 0
    state = e.get_optimization_state()
    assert state["algorithm"] == algo.value and state["n_trials"] > 0
    assert e.get_best_trials()


def test_suggestions_are_valid_in_space_and_inactive_params_normalised():
    e = make(Algorithm.RANDOM, trials=40)
    e.initialize()
    seen_hybrid = False
    while e.should_stop() is None:
        s = e.suggest_trial()
        assert REG.validate(s.config).valid
        assert 200 <= s.config["chunk_size"] <= 2000 and 0 <= s.config["chunk_overlap"] <= 100
        if s.config["retrieval_strategy"] != "hybrid":
            assert s.config["bm25_weight"] == REG.get("bm25_weight").default
        seen_hybrid |= s.config["retrieval_strategy"] == "hybrid"
        e.record_result(s.trial_id, landscape(s.config), cost=0)
    assert seen_hybrid
    # parameters outside the search space keep their baseline value
    assert s.config["temperature"] == BASE["temperature"]


def test_seeded_random_search_is_reproducible():
    def run(seed):
        e = make(Algorithm.RANDOM, trials=8, seed=seed)
        e.initialize()
        out = []
        while e.should_stop() is None:
            s = e.suggest_trial()
            out.append(s.config)
            e.record_result(s.trial_id, landscape(s.config), cost=0)
        return out
    assert run(3) == run(3)
    assert run(3) != run(4)


def test_duplicate_configuration_is_served_from_cache_not_reexecuted():
    sp = SearchSpace(parameters={"retrieval_strategy": ParamRange(choices=["dense", "sparse"])})
    e = make(Algorithm.RANDOM, trials=30, space=sp)
    e.initialize()
    executed, cached = 0, 0
    while e.should_stop() is None:
        s = e.suggest_trial()
        if s is None:
            break
        if s.cached_metrics is not None:
            cached += 1
            metrics = s.cached_metrics
        else:
            executed += 1
            metrics = landscape(s.config)
        e.record_result(s.trial_id, metrics, cost=0)
    assert executed == 2  # only two distinct configurations exist
    assert cached > 0


def test_grid_engine_enumerates_every_configuration_once_then_exhausts():
    sp = SearchSpace(parameters={"top_k": ParamRange(minimum=1, maximum=3),
                                 "retrieval_strategy": ParamRange(choices=["dense", "hybrid"])})
    e = make(Algorithm.GRID, trials=100, space=sp)
    assert isinstance(e, GridEngine)
    e.initialize()
    assert e.estimated_trials() == 6
    assert drive(e) == 6
    assert e.should_stop() == StopReason.SEARCH_SPACE_EXHAUSTED


def test_grid_engine_protects_against_combinatorial_explosion():
    sp = SearchSpace(parameters={k: None for k in
                                 ("chunk_size", "top_k", "temperature", "max_output_tokens",
                                  "abstention_threshold", "chunk_overlap")},
                     grid_points=6, max_grid_size=200)
    with pytest.raises(ValueError, match="grid"):
        make(Algorithm.GRID, space=sp).initialize()


def test_max_trials_budget_is_a_hard_stop():
    e = make(Algorithm.RANDOM, trials=7)
    e.initialize()
    assert drive(e) == 7
    assert e.should_stop() == StopReason.MAX_TRIALS


def test_cost_budget_stops_engine():
    e = make(Algorithm.RANDOM, trials=100, seed=1)
    e = create_engine(Algorithm.RANDOM, registry=REG, space=SPACE, base_config=BASE,
                      objectives=SINGLE, budget=Budget(max_cost=0.05), seed=1)
    e.initialize()
    n = 0
    while e.should_stop() is None:
        s = e.suggest_trial()
        e.record_result(s.trial_id, landscape(s.config), cost=0.02)
        n += 1
    assert e.should_stop() == StopReason.MAX_COST
    assert n * 0.02 <= 0.05 + 1e-9 + 0.02  # never more than one trial past, projected stop
    assert e.get_optimization_state()["spent_cost"] <= 0.05 + 1e-9


def test_infeasible_trials_are_never_reported_as_best():
    objs = ObjectiveSet(
        objectives=[Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=1)],
        constraints=[Constraint(metric="cost", op="<=", threshold=0.004)])
    e = make(Algorithm.TPE, objs, trials=40, seed=2)
    e.initialize()
    drive(e)
    best = e.get_best_trials()
    assert best
    assert all(b.feasible and b.metrics["cost"] <= 0.004 for b in best)
    feasible_scores = [b.score for b in best]
    assert feasible_scores == sorted(feasible_scores, reverse=True)


def test_failed_trial_is_recorded_and_does_not_poison_the_study():
    e = make(Algorithm.TPE, trials=12, seed=5)
    e.initialize()
    s = e.suggest_trial()
    e.record_failure(s.trial_id, "worker crashed", cost=0.004)
    assert e.get_optimization_state()["n_failed"] == 1
    assert e.get_optimization_state()["spent_cost"] == pytest.approx(0.004)  # failed work still costs
    drive(e)
    assert e.get_best_trials()


def test_tpe_learns_over_repeated_seeds_and_beats_baseline():
    """Measured, not asserted-to-win: report TPE vs random over repeated seeded runs."""
    base_score = landscape(BASE)["quality"]
    tpe, rnd = [], []
    for seed in range(5):
        for algo, bucket in ((Algorithm.TPE, tpe), (Algorithm.RANDOM, rnd)):
            e = make(algo, trials=40, seed=seed, name=f"{algo.value}{seed}")
            e.initialize()
            drive(e)
            bucket.append(e.get_best_trials()[0].metrics["quality"])
    assert statistics.mean(tpe) > base_score + 0.1
    assert statistics.mean(rnd) > base_score + 0.05
    # near the analytic optimum (1.0 - overlap/size noise floor ~ 0.99)
    assert statistics.mean(tpe) > 0.9
    print(f"\nTPE mean best={statistics.mean(tpe):.4f} random mean best={statistics.mean(rnd):.4f} "
          f"baseline={base_score:.4f}")


def test_nsga2_returns_a_valid_pareto_front_of_feasible_trials():
    e = make(Algorithm.NSGA2, MULTI, trials=60, seed=3)
    assert isinstance(e, OptunaEngine)
    e.initialize()
    drive(e)
    front = e.get_best_trials()
    assert len(front) >= 2
    from ragoptima.analytics.pareto import dominates
    vecs = [MULTI.vector(b.metrics) for b in front]
    for i, a in enumerate(vecs):
        for j, b in enumerate(vecs):
            assert i == j or not dominates(a, b, MULTI.directions)
    # the front shows a real trade-off: not all points share the same cost
    assert len({round(v[1], 6) for v in vecs}) > 1


def test_scalarized_strategy_is_explicit_for_tpe_and_pareto_for_nsga2():
    e = make(Algorithm.TPE, MULTI, trials=10, seed=1)
    e.initialize()
    drive(e)
    assert e.get_optimization_state()["strategy"] == "scalarized"
    assert len(e.get_best_trials()) <= 5  # ranked list, not a front
    e = make(Algorithm.NSGA2, MULTI, trials=10, seed=1)
    e.initialize()
    drive(e)
    assert e.get_optimization_state()["strategy"] == "pareto"
    with pytest.raises(ValueError, match="multi"):
        make(Algorithm.NSGA2, SINGLE)


def test_cost_only_budget_terminates_when_search_space_is_exhausted_by_duplicates():
    sp = SearchSpace(parameters={"retrieval_strategy": ParamRange(choices=["dense", "sparse"])})
    e = create_engine(Algorithm.RANDOM, registry=REG, space=sp, base_config=BASE,
                      objectives=SINGLE, budget=Budget(max_cost=10.0), seed=1)
    e.initialize()
    n = drive(e)
    assert n < 1000
    assert e.should_stop() == StopReason.SEARCH_SPACE_EXHAUSTED


def test_study_persists_and_resumes_after_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'optuna.db').as_posix()}"
    e1 = make(Algorithm.TPE, trials=6, storage=url, name="resume")
    e1.initialize()
    drive(e1)
    assert e1.get_optimization_state()["n_trials"] == 6
    best1 = e1.get_best_trials()[0]

    e2 = make(Algorithm.TPE, trials=10, storage=url, name="resume")  # "restarted process"
    e2.initialize()
    st = e2.get_optimization_state()
    assert st["n_trials"] == 6 and st["resumed"] is True
    assert e2.get_best_trials()[0].config == best1.config
    n_new = drive(e2)
    assert n_new == 4  # budget counts previous trials
    assert e2.get_optimization_state()["n_trials"] == 10


def test_interrupted_running_trial_is_not_counted_after_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'o.db').as_posix()}"
    e1 = make(Algorithm.TPE, trials=6, storage=url, name="intr")
    e1.initialize()
    e1.suggest_trial()  # asked but never told: process "crashes"
    e2 = make(Algorithm.TPE, trials=6, storage=url, name="intr")
    e2.initialize()
    assert e2.get_optimization_state()["n_trials"] == 0
    assert drive(e2) == 6
