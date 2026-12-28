"""Slice 10: experiment runner (execute a config over cases, with retries and partial failure)."""

import pytest

from ragoptima.adapters.base import AdapterError
from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.evaluation.evaluators import PricingTable, default_evaluators
from ragoptima.experiments.runner import ExperimentRunner
from ragoptima.synthetic.corpus import build_world


@pytest.fixture(scope="module")
def world():
    return build_world(seed=7)


def make_runner(adapter, **kw):
    return ExperimentRunner(adapter, default_evaluators(), PricingTable(), **kw)


def cases_of(world, n=10):
    cm = world.dataset.case_map()
    return [cm[i] for i in world.dataset.partitions["train"][:n]]


def test_run_returns_aggregate_per_case_results_and_reindex_flag(world):
    a = SyntheticRAGAdapter(world)
    a.connect()
    r = make_runner(a).run({"top_k": 5}, cases_of(world))
    assert r.aggregate.n_cases == 10 and r.aggregate.n_errors == 0
    assert len(r.case_evaluations) == 10
    assert r.aggregate.metrics["answer_correctness"] is not None
    assert r.cost == pytest.approx(r.aggregate.metrics["total_cost"])
    assert len(r.config_hash) == 64
    assert r.simulated is True


def test_run_is_deterministic(world):
    a = SyntheticRAGAdapter(world)
    a.connect()
    run = make_runner(a)
    cs = cases_of(world)
    assert run.run({"top_k": 4}, cs).aggregate.metrics == run.run({"top_k": 4}, cs).aggregate.metrics


def test_runner_applies_config_from_defaults_each_time_so_runs_do_not_leak_state(world):
    a = SyntheticRAGAdapter(world)
    a.connect()
    run = make_runner(a)
    cs = cases_of(world)
    first = run.run({"top_k": 4}, cs).aggregate.metrics
    run.run({"top_k": 15, "chunk_size": 400}, cs)
    assert run.run({"top_k": 4}, cs).aggregate.metrics == first


class FlakyAdapter(SyntheticRAGAdapter):
    def __init__(self, world, fail_first=0, always_fail_on=None, retryable=True):
        super().__init__(world)
        self.fail_first, self.always_fail_on, self.retryable = fail_first, always_fail_on, retryable
        self.calls = 0

    def execute_query(self, query):
        self.calls += 1
        if self.always_fail_on and self.always_fail_on in query:
            raise AdapterError("boom", retryable=self.retryable)
        if self.calls <= self.fail_first:
            raise AdapterError("rate limited", retryable=True)
        return super().execute_query(query)


def test_transient_failures_are_retried(world):
    a = FlakyAdapter(world, fail_first=2)
    a.connect()
    r = make_runner(a, max_retries=3).run({}, cases_of(world, 3))
    assert r.aggregate.n_errors == 0
    assert a.calls == 5


def test_exhausted_retries_become_case_errors_and_partial_results_survive(world):
    cs = cases_of(world, 5)
    a = FlakyAdapter(world, always_fail_on=cs[2].question)
    a.connect()
    r = make_runner(a, max_retries=1).run({}, cs)
    assert r.aggregate.n_errors == 1
    assert r.aggregate.metrics["error_rate"] == pytest.approx(0.2)
    assert r.aggregate.sample_sizes["answer_correctness"] == 4
    bad = [e for e in r.case_evaluations if e.error]
    assert bad[0].case_id == cs[2].id and "boom" in bad[0].error


def test_non_retryable_errors_are_not_retried(world):
    cs = cases_of(world, 2)
    a = FlakyAdapter(world, always_fail_on=cs[0].question, retryable=False)
    a.connect()
    make_runner(a, max_retries=5).run({}, cs)
    assert a.calls == 2  # one attempt for the failing case, one for the good case


def test_invalid_configuration_is_rejected_before_any_query(world):
    a = FlakyAdapter(world)
    a.connect()
    with pytest.raises(AdapterError):
        make_runner(a).run({"chunk_size": 200, "chunk_overlap": 250}, cases_of(world, 2))
    assert a.calls == 0


def test_all_cases_failing_raises_so_trials_are_marked_failed(world):
    cs = cases_of(world, 3)
    a = FlakyAdapter(world, fail_first=10**6)
    a.connect()
    r = make_runner(a, max_retries=0, fail_threshold=1.0).run({}, cs)
    assert r.failed  # flagged, not silently scored
    assert "rate limited" in r.failure_reason  # root cause surfaced, not just a percentage


def test_cost_limit_aborts_the_run_before_it_can_overshoot(world):
    a = SyntheticRAGAdapter(world)
    a.connect()
    run = make_runner(a)
    cs = cases_of(world, 20)
    full = run.run({}, cs)
    limit = full.cost * 0.4
    r = run.run({}, cs, cost_limit=limit)
    assert r.budget_aborted and r.failed and "cost" in r.failure_reason
    assert 0 < len(r.case_evaluations) < 20
    assert r.cost <= limit  # the cap is never exceeded
    assert not run.run({}, cs, cost_limit=full.cost * 2).budget_aborted
