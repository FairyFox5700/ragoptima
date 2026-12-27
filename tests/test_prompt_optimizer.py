"""Phase 6: prompt-optimization extension seam. Built-in deterministic version selection works;
DSPy is an optional extra and is reported honestly as unavailable without it."""

from __future__ import annotations

import pytest

from ragoptima.optimization import prompt_optimizer as po
from ragoptima.optimization.objectives import Direction, Objective, ObjectiveSet, preset

OBJ = ObjectiveSet(objectives=[
    Objective(metric="answer_correctness", direction=Direction.MAXIMIZE, lower=0, upper=1)])
CANDS = [po.PromptCandidate(id="v1"), po.PromptCandidate(id="v2"), po.PromptCandidate(id="v3")]


def make_eval(train, val, calls=None):
    def evaluate(candidate, partition):
        if calls is not None:
            calls.append((candidate.id, partition))
        table = {"train": train, "validation": val}[partition]
        return {"answer_correctness": table[candidate.id]}
    return evaluate


def test_selector_shortlists_on_train_but_selects_on_validation():
    train = {"v1": 0.5, "v2": 0.9, "v3": 0.8}
    val = {"v1": 0.5, "v2": 0.4, "v3": 0.7}  # train favourite v2 loses on validation
    calls = []
    res = po.VersionedPromptSelector(top_n=2).optimize(CANDS, make_eval(train, val, calls), OBJ)
    assert res.selected_candidate_id == "v3" and res.selected_on == "validation"
    assert {c for c, p in calls if p == "validation"} == {"v2", "v3"}  # v1 never reached validation
    assert {p for _c, p in calls} == {"train", "validation"}
    assert [e.partition for e in res.evaluations].count("train") == 3
    assert res.optimizer == "versioned_selector" and res.simulated_note is None


def test_selector_is_deterministic_and_breaks_ties_by_candidate_id():
    same = {"v1": 0.6, "v2": 0.6, "v3": 0.6}
    a = po.VersionedPromptSelector().optimize(CANDS, make_eval(same, same), OBJ)
    b = po.VersionedPromptSelector().optimize(list(reversed(CANDS)), make_eval(same, same), OBJ)
    assert a.selected_candidate_id == b.selected_candidate_id == "v1"


def test_evaluator_can_only_ever_be_asked_for_train_or_validation():
    seen = []

    def evaluate(candidate, partition):
        seen.append(partition)
        return {"answer_correctness": 0.5}
    po.VersionedPromptSelector().optimize(CANDS, evaluate, OBJ)
    assert set(seen) <= {"train", "validation"}

    def sneaky(candidate, partition):
        return {"answer_correctness": 0.5}
    with pytest.raises(ValueError, match="holdout"):
        po.VersionedPromptSelector().optimize(
            CANDS, sneaky, OBJ, partitions=("train", "holdout"))  # type: ignore[arg-type]


def test_failed_or_partial_candidates_are_excluded_not_selected():
    def evaluate(candidate, partition):
        if candidate.id == "v2":
            raise RuntimeError("backend down")
        if candidate.id == "v3":
            return {"answer_correctness": None}
        return {"answer_correctness": 0.4}
    res = po.VersionedPromptSelector().optimize(CANDS, evaluate, OBJ)
    assert res.selected_candidate_id == "v1"
    excluded = {e.candidate_id: e.excluded_reason for e in res.evaluations if e.excluded_reason}
    assert "backend down" in excluded["v2"] and "answer_correctness" in excluded["v3"]


def test_no_viable_candidate_selects_nothing_and_says_so():
    res = po.VersionedPromptSelector().optimize(
        CANDS, lambda c, p: {"answer_correctness": None}, OBJ)
    assert res.selected_candidate_id is None and "no viable" in res.notes[0].lower()


def test_empty_or_duplicate_candidates_are_rejected():
    ev = make_eval({}, {})
    with pytest.raises(ValueError, match="at least one"):
        po.VersionedPromptSelector().optimize([], ev, OBJ)
    with pytest.raises(ValueError, match="duplicate"):
        po.VersionedPromptSelector().optimize([CANDS[0], CANDS[0]], ev, OBJ)


def test_constraint_violating_candidates_are_not_selected():
    objs = preset("cost_efficiency")  # requires answer_correctness >= 0.6

    def evaluate(candidate, partition):
        return {"answer_correctness": {"v1": 0.3, "v2": 0.7, "v3": 0.65}[candidate.id],
                "hallucination_rate": 0.1, "p95_latency_ms": 1000,
                "cost_per_query": {"v1": 0.0001, "v2": 0.009, "v3": 0.002}[candidate.id]}
    res = po.VersionedPromptSelector(top_n=3).optimize(CANDS, evaluate, objs)
    assert res.selected_candidate_id == "v3"  # v1 is cheapest but infeasible


def test_dspy_is_honestly_unavailable_without_the_optional_extra(monkeypatch):
    monkeypatch.setattr(po, "_module_available", lambda name: False)
    opt = po.DSPyPromptOptimizer()
    av = opt.availability()
    assert av.available is False and "ragoptima[dspy]" in av.install_hint
    with pytest.raises(po.PromptOptimizerUnavailable, match="dspy"):
        opt.optimize(CANDS, make_eval({}, {}), OBJ)


def test_dspy_installed_but_without_a_compile_bridge_is_still_reported_unavailable(monkeypatch):
    monkeypatch.setattr(po, "_module_available", lambda name: True)
    av = po.DSPyPromptOptimizer().availability()
    assert av.available is False and "bridge" in (av.reason or "")


def test_dspy_with_an_injected_bridge_runs_through_the_same_partition_guard(monkeypatch):
    monkeypatch.setattr(po, "_module_available", lambda name: True)
    asked = []

    def bridge(candidates, evaluate, objectives):
        asked.append(evaluate(candidates[0], "train"))
        evaluate(candidates[0], "holdout")  # a buggy bridge must not reach the holdout
        return candidates[0].id

    opt = po.DSPyPromptOptimizer(compile_fn=bridge)
    assert opt.availability().available is True
    with pytest.raises(ValueError, match="holdout"):
        opt.optimize(CANDS, make_eval({"v1": 0.5}, {"v1": 0.5}), OBJ)
    assert asked  # the legal call was served


def test_registry_lists_optimizers_with_availability_and_rejects_unknown(monkeypatch):
    monkeypatch.setattr(po, "_module_available", lambda name: False)
    listing = {o["name"]: o for o in po.list_prompt_optimizers()}
    assert listing["versioned_selector"]["available"] is True
    assert listing["dspy"]["available"] is False and listing["dspy"]["requires_extra"] == "dspy"
    assert po.get_prompt_optimizer("versioned_selector").name == "versioned_selector"
    with pytest.raises(KeyError, match="unknown prompt optimizer"):
        po.get_prompt_optimizer("magic")
