"""Slice 11: SQLAlchemy persistence (SQLite locally, PostgreSQL as target), immutability."""

import pytest

from ragoptima.config.registry import default_registry
from ragoptima.config.snapshot import ConfigSnapshot
from ragoptima.evaluation.aggregate import AggregateResult
from ragoptima.evaluation.evaluators import CaseEvaluation
from ragoptima.optimization.engine import TrialRecord
from ragoptima.persistence.db import Database
from ragoptima.persistence.models import ConfigSnapshotRow, DatasetVersionRow, TrialRow
from ragoptima.persistence.repository import ImmutableRecordError, Repository
from ragoptima.synthetic.corpus import build_world

REG = default_registry()


@pytest.fixture
def repo(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'r.db').as_posix()}")
    db.create_all()
    return Repository(db)


def snap(**over):
    return ConfigSnapshot.create(REG, {**REG.defaults(), **over}, description="t")


def trial(n=0, cfg=None, score=0.5, feasible=True):
    cfg = cfg or REG.defaults()
    return TrialRecord(trial_id=n, config=cfg, config_hash=f"h{n}", metrics={"quality": score},
                       score=score, feasible=feasible, cost=0.001)


def agg():
    return AggregateResult(n_cases=1, n_errors=0, metrics={"answer_correctness": 0.5},
                           sample_sizes={"answer_correctness": 1})


def test_snapshot_roundtrip_preserves_values_hash_and_lineage(repo):
    parent = snap()
    child = parent.derive(REG, {"top_k": 9}, description="child")
    repo.save_snapshot(parent)
    repo.save_snapshot(child)
    got = repo.get_snapshot(child.config_id)
    assert got.hash == child.hash and got.values["top_k"] == 9
    assert got.parent_id == parent.config_id and got.version == 2
    assert [s.config_id for s in repo.snapshot_history(child.config_id)] == [
        parent.config_id, child.config_id]


def test_saving_same_snapshot_twice_is_idempotent(repo):
    s = snap()
    repo.save_snapshot(s)
    repo.save_snapshot(s)
    assert len(repo.list_snapshots()) == 1


def test_snapshot_rows_cannot_be_modified_or_deleted(repo):
    s = snap()
    repo.save_snapshot(s)
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.get(ConfigSnapshotRow, s.config_id).values_json = {"top_k": 99}
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.delete(ses.get(ConfigSnapshotRow, s.config_id))
    assert repo.get_snapshot(s.config_id).values["top_k"] == 5


def test_dataset_version_roundtrip_and_immutability(repo):
    dv = build_world(seed=7).dataset
    key = repo.save_dataset_version(dv)
    assert key == dv.content_hash
    got = repo.get_dataset_version(key)
    assert got.content_hash == dv.content_hash and len(got.cases) == len(dv.cases)
    assert got.partitions == dv.partitions
    repo.save_dataset_version(dv)  # idempotent
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.get(DatasetVersionRow, key).name = "tampered"


def test_study_lifecycle_and_trial_persistence_with_checkpointing(repo):
    s = snap()
    repo.save_snapshot(s)
    sid = repo.create_study(name="demo", algorithm="tpe", spec={"seed": 1},
                            baseline_config_id=s.config_id, dataset_key="k", simulated=True)
    assert repo.get_study(sid)["status"] == "created"
    repo.set_study_status(sid, "running")
    for i in range(3):
        c = snap(top_k=3 + i)
        repo.save_snapshot(c)
        repo.add_trial(sid, trial(i, dict(c.values), score=0.1 * i), partition="train",
                       config_id=c.config_id,
                       case_evaluations=[CaseEvaluation(case_id="a", metrics={"x": 1.0})])
    repo.add_failed_trial(sid, number=3, reason="boom")
    trials = repo.list_trials(sid)
    assert [t["number"] for t in trials] == [0, 1, 2, 3]
    assert trials[3]["state"] == "failed" and trials[3]["error"] == "boom"
    assert trials[1]["config"]["top_k"] == 4 and trials[1]["state"] == "complete"
    assert repo.list_trials(sid, sort="score", descending=True)[0]["number"] == 2
    assert len(repo.list_trials(sid, limit=2, offset=1)) == 2
    assert [t["number"] for t in repo.list_trials(sid, state="failed")] == [3]
    assert repo.count_trials(sid) == 4
    repo.set_study_status(sid, "completed", stop_reason="max_trials", summary={"best": 1})
    st = repo.get_study(sid)
    assert st["status"] == "completed" and st["stop_reason"] == "max_trials"
    assert st["summary"] == {"best": 1} and st["spec"] == {"seed": 1}


def test_trials_are_immutable_once_recorded(repo):
    s = snap()
    repo.save_snapshot(s)
    sid = repo.create_study(name="d", algorithm="random", spec={}, baseline_config_id=s.config_id,
                            dataset_key="k", simulated=True)
    repo.add_trial(sid, trial(0), partition="train", config_id=s.config_id, case_evaluations=[])
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.query(TrialRow).filter_by(study_id=sid, number=0).one().score = 9.9
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.delete(ses.query(TrialRow).filter_by(study_id=sid, number=0).one())


def test_duplicate_trial_number_in_a_study_is_rejected(repo):
    s = snap()
    repo.save_snapshot(s)
    sid = repo.create_study(name="d", algorithm="random", spec={}, baseline_config_id=s.config_id,
                            dataset_key="k", simulated=True)
    repo.add_trial(sid, trial(0), partition="train", config_id=s.config_id, case_evaluations=[])
    with pytest.raises(ValueError, match="already"):
        repo.add_trial(sid, trial(0), partition="train", config_id=s.config_id, case_evaluations=[])


def test_evaluations_are_persisted_with_partition_and_kind(repo):
    s = snap()
    repo.save_snapshot(s)
    sid = repo.create_study(name="d", algorithm="random", spec={}, baseline_config_id=s.config_id,
                            dataset_key="k", simulated=True)
    eid = repo.save_evaluation(
        kind="baseline", partition="train", study_id=sid, config_id=s.config_id, aggregate=agg(),
        case_evaluations=[CaseEvaluation(case_id="a", metrics={"answer_correctness": 0.5})],
        cost=0.01, simulated=True)
    repo.save_evaluation(kind="holdout", partition="holdout", study_id=sid, config_id=s.config_id,
                         aggregate=agg(), case_evaluations=[], cost=0.0, simulated=True)
    got = repo.get_evaluation(eid)
    assert got["kind"] == "baseline" and got["aggregate"].metrics["answer_correctness"] == 0.5
    assert got["case_evaluations"][0].case_id == "a" and got["simulated"] is True
    assert [e["kind"] for e in repo.list_evaluations(study_id=sid)] == ["baseline", "holdout"]
    assert [e["kind"] for e in repo.list_evaluations(kind="holdout")] == ["holdout"]


def test_persistence_survives_reopening_the_database(tmp_path):
    url = f"sqlite:///{(tmp_path / 'p.db').as_posix()}"
    db1 = Database(url)
    db1.create_all()
    r1 = Repository(db1)
    s = snap()
    r1.save_snapshot(s)
    sid = r1.create_study(name="persist", algorithm="tpe", spec={"a": 1},
                          baseline_config_id=s.config_id, dataset_key="k", simulated=True)
    r1.add_trial(sid, trial(0), partition="train", config_id=s.config_id, case_evaluations=[])
    db1.dispose()
    r2 = Repository(Database(url))
    assert r2.get_study(sid)["name"] == "persist"
    assert r2.count_trials(sid) == 1


def test_json_exports_round_trip_a_snapshot(repo):
    s = snap(top_k=7)
    repo.save_snapshot(s)
    assert '"top_k": 7' in repo.export_snapshot(s.config_id, "json")
    assert "top_k: 7" in repo.export_snapshot(s.config_id, "yaml")
    with pytest.raises(ValueError):
        repo.export_snapshot(s.config_id, "xml")


def test_unknown_study_raises_keyerror(repo):
    with pytest.raises(KeyError):
        repo.get_study("00000000-0000-0000-0000-000000000000")
