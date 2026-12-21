"""Slice 13: end-to-end optimization service (baseline -> loop -> validation -> holdout -> report
-> export) on the synthetic RAG. Includes the data-leakage and reliability tests."""

from __future__ import annotations

import pytest

from ragoptima.adapters.base import AdapterError
from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.optimization.budget import Budget
from ragoptima.optimization.engine import Algorithm
from ragoptima.optimization.objectives import (
    Constraint,
    Direction,
    Objective,
    ObjectiveSet,
    preset,
)
from ragoptima.optimization.search_space import ParamRange, SearchSpace
from ragoptima.persistence.db import Database
from ragoptima.persistence.repository import Repository
from ragoptima.service import ExportRefused, OptimizationService, OptimizationSpec
from ragoptima.synthetic.corpus import build_world


@pytest.fixture(scope="module")
def world():
    return build_world(seed=7)


class SpyAdapter(SyntheticRAGAdapter):
    """Records (config-hash, question) pairs so tests can audit which data was touched."""

    def __init__(self, world, log, fail_when=None):
        super().__init__(world)
        self.log = log
        self.fail_when = fail_when

    def execute_query(self, query):
        if self.fail_when and self.fail_when(self.get_configuration()):
            raise AdapterError("simulated worker failure", retryable=False)
        self.log.append((tuple(sorted(self.get_configuration().items())), query))
        return super().execute_query(query)


def make_service(world, tmp_path, log=None, fail_when=None, name="svc"):
    db = Database(f"sqlite:///{(tmp_path / (name + '.db')).as_posix()}")
    db.create_all()
    log = log if log is not None else []
    return OptimizationService(
        world=world, repo=Repository(db),
        adapter_factory=lambda w: _connected(SpyAdapter(w, log, fail_when)),
        optuna_storage_dir=tmp_path,
    ), log


def _connected(a):
    a.connect()
    return a


SMALL_SPACE = SearchSpace(parameters={
    "top_k": ParamRange(minimum=3, maximum=12),
    "system_prompt_version": None,
    "reranker_enabled": None,
    "retrieval_strategy": ParamRange(choices=["dense", "hybrid"]),
})


def spec(**over) -> OptimizationSpec:
    base = dict(
        name="t", algorithm=Algorithm.TPE, search_space=SMALL_SPACE,
        objectives=preset("quality_first"), budget=Budget(max_trials=12), seed=3,
        top_n_for_validation=3,
    )
    base.update(over)
    return OptimizationSpec(**base)


def test_baseline_is_measured_persisted_and_labelled_simulated(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    ev = svc.run_baseline()
    assert ev["kind"] == "baseline" and ev["partition"] == "train" and ev["simulated"] is True
    m = ev["aggregate"].metrics
    assert 0 < m["answer_correctness"] < 1 and m["p95_latency_ms"] > 0 and m["cost_per_query"] > 0
    assert svc.repo.get_evaluation(ev["id"])["aggregate"].metrics == m


def test_optimization_improves_on_baseline_with_real_experiments(world, tmp_path):
    svc, log = make_service(world, tmp_path)
    res = svc.run_optimization(spec())
    study = svc.repo.get_study(res.study_id)
    assert study["status"] == "completed" and study["stop_reason"] == "max_trials"
    assert res.n_trials == 12
    assert res.best_score > res.baseline_score  # same objective, same data partition
    assert res.winner_config != res.baseline_config
    assert res.improvement > 0
    # trials were really executed through the adapter
    assert len(log) > 12 * len(svc.partitioned.train())
    assert svc.repo.count_trials(res.study_id, state="complete") == 12
    assert study["simulated"] is True


def test_optimization_is_deterministic_for_a_seed(world, tmp_path):
    a, _ = make_service(world, tmp_path, name="a")
    b, _ = make_service(world, tmp_path, name="b")
    ra = a.run_optimization(spec(budget=Budget(max_trials=8)))
    rb = b.run_optimization(spec(budget=Budget(max_trials=8)))
    assert ra.winner_config == rb.winner_config
    assert ra.best_score == pytest.approx(rb.best_score)


def test_holdout_is_never_used_for_search_or_selection(world, tmp_path):
    svc, log = make_service(world, tmp_path)
    holdout_q = {c.question for c in svc.partitioned.holdout(reason="test setup")}
    svc.partitioned.holdout_access_count = 0  # reset audit counter after our own peek
    svc.partitioned.holdout_access_log.clear()
    log.clear()
    res = svc.run_optimization(spec())
    used_on_holdout = [(cfg, q) for cfg, q in log if q in holdout_q]
    assert used_on_holdout, "holdout must be evaluated once, at the end"
    # only baseline and the single selected winner ever touch the holdout
    assert len({cfg for cfg, _ in used_on_holdout}) <= 2
    first_holdout = next(i for i, (_c, q) in enumerate(log) if q in holdout_q)
    last_non_holdout_trial = max(i for i, (_c, q) in enumerate(log) if q not in holdout_q)
    assert first_holdout > last_non_holdout_trial  # strictly after every search/selection query
    assert svc.partitioned.holdout_access_count == 1
    assert "final" in svc.partitioned.holdout_access_log[0]
    # persisted evidence of the same fact
    kinds = {e["kind"]: e for e in svc.repo.list_evaluations(study_id=res.study_id)}
    assert kinds["holdout"]["partition"] == "holdout"
    assert all(t["partition"] == "train" for t in svc.repo.list_trials(res.study_id))


def test_poisoned_holdout_does_not_change_the_selected_configuration(world, tmp_path):
    """Black-box leakage test: corrupt every holdout case's labels; the winner must not change."""
    from ragoptima.datasets.model import DatasetVersion, TestCase
    cmap = world.dataset.case_map()
    hold = set(world.dataset.partitions["holdout"])
    cases = []
    for c in world.dataset.cases:
        if c.id in hold:
            c = TestCase(id=c.id, question=c.question, expected_answer="poison " + c.id,
                         expected_document_ids=["doc_000"], reference_contexts=["poison"],
                         expected_citations=["doc_000"], metadata=c.metadata, tags=c.tags)
        cases.append(c)
    poisoned = type(world)(seed=world.seed, documents=world.documents,
                           dataset=DatasetVersion.create(world.dataset.name, cases,
                                                         world.dataset.partitions))
    assert cmap  # silence linters
    a, _ = make_service(world, tmp_path, name="clean")
    b, _ = make_service(poisoned, tmp_path, name="poison")
    ra = a.run_optimization(spec(budget=Budget(max_trials=8)))
    rb = b.run_optimization(spec(budget=Budget(max_trials=8)))
    assert ra.winner_config == rb.winner_config
    assert ra.best_score == pytest.approx(rb.best_score)
    ha = a.repo.list_evaluations(study_id=ra.study_id, kind="holdout")[0]["aggregate"].metrics
    hb = b.repo.list_evaluations(study_id=rb.study_id, kind="holdout")[0]["aggregate"].metrics
    assert ha["answer_correctness"] != hb["answer_correctness"]  # only the *report* differs


def test_winner_is_selected_on_validation_not_train(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec())
    evals = svc.repo.list_evaluations(study_id=res.study_id, kind="validation")
    assert 1 <= len(evals) <= 3  # one per shortlisted candidate
    assert all(e["partition"] == "validation" for e in evals)
    assert res.selected_on == "validation"


def test_cost_budget_is_a_hard_limit_including_baseline(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    base_cost = svc.run_baseline()["cost"]
    svc2, _ = make_service(world, tmp_path, name="c2")
    res = svc2.run_optimization(spec(budget=Budget(max_cost=base_cost * 4.5)))
    study = svc2.repo.get_study(res.study_id)
    assert study["stop_reason"] == "max_cost"
    assert res.total_search_cost <= base_cost * 4.5 + 1e-9


def test_failed_trials_are_recorded_and_search_continues(world, tmp_path):
    space = SearchSpace(parameters={"top_k": ParamRange(choices=[3, 4, 15]),
                                    "system_prompt_version": ParamRange(choices=["v1", "v2"])})
    svc, _ = make_service(world, tmp_path, fail_when=lambda c: c["top_k"] == 15)
    res = svc.run_optimization(spec(search_space=space, algorithm=Algorithm.RANDOM,
                                    budget=Budget(max_trials=10)))
    failed = svc.repo.list_trials(res.study_id, state="failed")
    assert failed and all("simulated worker failure" in t["error"] for t in failed)
    assert svc.repo.count_trials(res.study_id, state="complete") > 0
    assert all(t["config"]["top_k"] != 15 for t in svc.repo.list_trials(res.study_id, state="complete"))
    assert res.winner_config["top_k"] != 15


def test_duplicate_configurations_are_cached_not_rerun(world, tmp_path):
    space = SearchSpace(parameters={"system_prompt_version": ParamRange(choices=["v1", "v2"])})
    svc, log = make_service(world, tmp_path)
    res = svc.run_optimization(spec(search_space=space, algorithm=Algorithm.RANDOM,
                                    budget=Budget(max_trials=8)))
    trials = svc.repo.list_trials(res.study_id)
    assert sum(1 for t in trials if t["cached"]) >= 5
    assert all(t["cost"] == 0 for t in trials if t["cached"])


def test_resume_continues_the_same_study_after_restart(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec(budget=Budget(max_trials=5)))
    assert svc.repo.count_trials(res.study_id) == 5
    svc2, _ = make_service(world, tmp_path)  # new process, same DB + Optuna storage
    res2 = svc2.resume_study(res.study_id, budget=Budget(max_trials=9))
    assert res2.study_id == res.study_id
    assert svc2.repo.count_trials(res.study_id) == 9
    assert [t["number"] for t in svc2.repo.list_trials(res.study_id)] == list(range(9))


def test_nsga2_study_exposes_a_pareto_front_of_validated_trials(world, tmp_path):
    objectives = ObjectiveSet(
        objectives=[
            Objective(metric="answer_correctness", direction=Direction.MAXIMIZE, lower=0, upper=1),
            Objective(metric="cost_per_query", direction=Direction.MINIMIZE, lower=0, upper=0.01),
        ],
        constraints=[Constraint(metric="p95_latency_ms", op="<=", threshold=6000)])
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec(algorithm=Algorithm.NSGA2, objectives=objectives,
                                    budget=Budget(max_trials=24), top_n_for_validation=3))
    front = svc.pareto_front(res.study_id)
    assert len(front) >= 2
    from ragoptima.analytics.pareto import dominates
    vecs = [objectives.vector(t["metrics"]) for t in front]
    for i, a in enumerate(vecs):
        for j, b in enumerate(vecs):
            assert i == j or not dominates(a, b, objectives.directions)


def test_report_contains_baseline_holdout_regression_and_simulation_label(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec())
    rep = svc.report(res.study_id)
    assert rep["simulated"] is True and "SIMULATED" in rep["notice"]
    for key in ("baseline", "winner", "holdout", "comparison", "regressions", "limitations",
                "budget", "algorithm", "strategy_explanation", "n_trials"):
        assert key in rep, key
    assert rep["holdout"]["baseline"]["answer_correctness"] is not None
    assert rep["comparison"]["answer_correctness"]["n_pairs"] > 10
    assert any("holdout" in lim.lower() for lim in rep["limitations"])
    assert rep["limitations"]  # statistical limitations always stated


def test_export_requires_holdout_validation_and_explicit_approval(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec())
    with pytest.raises(ExportRefused, match="approv"):
        svc.export_configuration(res.study_id, fmt="json", approved_by="")
    out = svc.export_configuration(res.study_id, fmt="yaml", approved_by="ira")
    assert "top_k" in out["content"] and out["approved_by"] == "ira"
    assert out["holdout_evaluation_id"] and out["simulated"] is True
    assert "not applied" in out["notice"].lower()  # never modifies production systems


def test_export_is_refused_when_study_has_no_holdout_validation(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    snap = svc.baseline_snapshot()
    sid = svc.repo.create_study("empty", "tpe", {}, snap.config_id, world.dataset.content_hash, True)
    with pytest.raises(ExportRefused, match="holdout"):
        svc.export_configuration(sid, fmt="json", approved_by="ira")


def test_unsupported_search_space_is_rejected_before_any_trial(world, tmp_path):
    svc, log = make_service(world, tmp_path)
    with pytest.raises(ValueError, match="unknown parameter"):
        svc.run_optimization(spec(search_space=SearchSpace(parameters={"warp_drive": None})))
    assert log == []


def test_cancellation_stops_the_loop(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    calls = {"n": 0}

    def on_trial(_rec):
        calls["n"] += 1
        if calls["n"] == 3:
            svc.cancel()

    res = svc.run_optimization(spec(budget=Budget(max_trials=50)), on_trial=on_trial)
    assert svc.repo.get_study(res.study_id)["stop_reason"] == "cancelled"
    assert res.n_trials == 3


def test_report_carries_an_honest_verdict(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec())
    rep = svc.report(res.study_id)
    v = rep["verdict"]
    assert v["level"] in {"confirmed", "directional", "improved_with_regressions", "not_confirmed"}
    assert v["text"]
    if rep["regressions"]["has_regressions"]:
        assert v["level"] in {"improved_with_regressions", "not_confirmed"}
    if v["level"] == "confirmed":
        assert not rep["regressions"]["has_regressions"]
        assert any(c["significant"] for c in rep["comparison"].values())
