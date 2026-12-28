"""Orchestration against the REAL optimization service (synthetic RAG, SQLite): pause/resume and
crash-retry resume from the persisted checkpoint without repeating or losing trials."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ragoptima.observability.telemetry import Telemetry
from ragoptima.optimization.engine import Algorithm
from ragoptima.orchestration.backends import InlineBackend
from ragoptima.orchestration.executor import JobExecutor
from ragoptima.orchestration.jobs import JobStore
from ragoptima.orchestration.manager import Actor, JobManager
from ragoptima.orchestration.runtime import make_service_factory, spec_validator
from ragoptima.persistence.db import Database
from ragoptima.persistence.models import EvaluationRow, StudyRow, TrialRow
from ragoptima.settings import PlatformSettings
from tests.fakes import job_spec

ACTOR = Actor(id="it", tenant_id="acme", role="operator")
TRIALS = 6


@pytest.fixture
def stack(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'real.db').as_posix()}")
    db.create_all()
    store = JobStore(db)
    settings = PlatformSettings(job_retry_backoff_seconds=0, job_heartbeat_seconds=0.2)
    base_factory = make_service_factory(db, tmp_path / "data")
    hooks: dict[str, object] = {}

    def factory():
        svc = base_factory()
        orig_add = svc.repo.add_trial
        counter = {"n": 0}

        def add_trial(*a, **kw):
            orig_add(*a, **kw)
            counter["n"] += 1
            if hooks.get("after_trial"):
                hooks["after_trial"](counter["n"])  # type: ignore[operator]

        svc.repo.add_trial = add_trial  # type: ignore[method-assign]
        orig_run = svc._run

        def run(config, cases, cost_limit=None):
            if hooks.get("before_run"):
                hooks["before_run"]()  # type: ignore[operator]
            return orig_run(config, cases, cost_limit)

        svc._run = run  # type: ignore[method-assign]
        return svc

    ex = JobExecutor(store, factory, settings, telemetry=Telemetry(), owner="w")
    mgr = JobManager(store, InlineBackend(ex, sleep=lambda s: None), settings,
                     validate_spec=spec_validator, telemetry=Telemetry())
    return db, store, mgr, hooks


def trial_numbers(db, study_id):
    with db.session() as ses:
        return sorted(ses.scalars(select(TrialRow.number).where(TrialRow.study_id == study_id)))


def test_background_job_runs_a_real_study_end_to_end(stack):
    db, store, mgr, _ = stack
    job, _ = mgr.submit(ACTOR, job_spec(Algorithm.RANDOM, TRIALS), "e2e")
    assert job["status"] == "succeeded", job
    assert job["result"]["n_trials"] == TRIALS
    assert job["result"]["holdout_improvement"] is not None
    assert trial_numbers(db, job["study_id"]) == list(range(TRIALS))
    with db.session() as ses:
        kinds = [e.kind for e in ses.scalars(select(EvaluationRow).where(
            EvaluationRow.study_id == job["study_id"]))]
        assert kinds.count("holdout") == 1                 # holdout evaluated exactly once
        assert ses.get(StudyRow, job["study_id"]).status == "completed"


def test_pause_then_resume_finishes_the_same_study_without_repeating_trials(stack):
    db, store, mgr, hooks = stack
    box: dict[str, str] = {}
    orig_set = store.set_study
    store.set_study = lambda j, s: (box.update(job=j), orig_set(j, s))[1]  # type: ignore[method-assign]
    hooks["after_trial"] = lambda n: mgr.pause(ACTOR, box["job"]) if n == 2 else None
    job, _ = mgr.submit(ACTOR, job_spec(Algorithm.TPE, TRIALS), "pr")
    assert job["status"] == "paused"
    sid = job["study_id"]
    assert trial_numbers(db, sid) == [0, 1]
    with db.session() as ses:
        assert ses.get(StudyRow, sid).status == "paused"
        assert not [e for e in ses.scalars(select(EvaluationRow).where(
            EvaluationRow.study_id == sid, EvaluationRow.kind == "holdout"))]  # no holdout yet
    hooks.clear()
    resumed = mgr.resume(ACTOR, job["id"])
    assert resumed["status"] == "succeeded" and resumed["study_id"] == sid
    assert trial_numbers(db, sid) == list(range(TRIALS))
    with db.session() as ses:
        assert len(list(ses.scalars(select(EvaluationRow).where(
            EvaluationRow.study_id == sid, EvaluationRow.kind == "holdout")))) == 1


def test_crash_mid_study_is_retried_from_the_optuna_checkpoint(stack):
    db, store, mgr, hooks = stack
    state = {"calls": 0}

    def explode_once():
        state["calls"] += 1
        if state["calls"] == 5:  # baseline + 3 completed trials, then trial 4's run blows up
            raise RuntimeError("simulated worker crash")

    hooks["before_run"] = explode_once
    job, _ = mgr.submit(ACTOR, job_spec(Algorithm.RANDOM, TRIALS), "crash")
    assert job["status"] == "succeeded" and job["attempt"] == 2, job
    numbers = trial_numbers(db, job["study_id"])
    assert len(numbers) == TRIALS and len(set(numbers)) == TRIALS   # none lost, none duplicated
    assert numbers[:3] == [0, 1, 2]


def test_invalid_search_space_is_rejected_at_submit_time(stack):
    _, _, mgr, _ = stack
    spec = job_spec()
    spec["search_space"]["parameters"] = {"not_a_param": None}
    with pytest.raises(ValueError, match="invalid search space"):
        mgr.submit(ACTOR, spec, "bad")
