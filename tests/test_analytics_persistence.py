"""Phase 7: persistence for analysis results (importance, recommendations, reports...) and
experiment comparisons - idempotent, immutable, survive restarts."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from ragoptima.config.registry import default_registry
from ragoptima.config.snapshot import ConfigSnapshot
from ragoptima.persistence.db import Database
from ragoptima.persistence.models import AnalysisRow, ComparisonRow
from ragoptima.persistence.repository import ImmutableRecordError, Repository


@pytest.fixture()
def repo(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'a.db').as_posix()}")
    db.create_all()
    return Repository(db)


def make_study(repo):
    s = ConfigSnapshot.create(default_registry(), default_registry().defaults())
    repo.save_snapshot(s)
    sid = repo.create_study("s", "tpe", {}, s.config_id, "k", True)
    return sid, s


def test_analysis_results_roundtrip_and_are_idempotent_per_fingerprint(repo):
    sid, _ = make_study(repo)
    a = repo.save_analysis(sid, "importance", {"target": "score"}, "fp1", {"x": [1, 2]})
    again = repo.save_analysis(sid, "importance", {"target": "score"}, "fp1", {"x": [1, 2]})
    assert a == again
    other = repo.save_analysis(sid, "importance", {"target": "cost"}, "fp2", {"x": [3]})
    assert other != a
    row = repo.get_analysis(a)
    assert row["study_id"] == sid and row["kind"] == "importance"
    assert row["payload"] == {"x": [1, 2]} and row["params"] == {"target": "score"}
    assert row["fingerprint"] == "fp1" and row["created_at"]
    assert repo.find_analysis(sid, "importance", "fp2")["id"] == other
    assert repo.find_analysis(sid, "importance", "nope") is None
    assert repo.find_analysis(sid, "recommendations", "fp1") is None
    assert [r["id"] for r in repo.list_analyses(sid)] == [a, other]
    assert [r["id"] for r in repo.list_analyses(sid, kind="importance")] == [a, other]
    assert repo.list_analyses(sid, kind="report") == []
    assert repo.latest_analysis(sid, "importance")["id"] == other
    assert repo.latest_analysis(sid, "report") is None


def test_unknown_analysis_id_raises_keyerror(repo):
    with pytest.raises(KeyError):
        repo.get_analysis("missing")


def test_analysis_requires_an_existing_study(repo):
    with pytest.raises(IntegrityError):
        repo.save_analysis("no-such-study", "importance", {}, "fp", {})


def test_analysis_rows_are_immutable(repo):
    sid, _ = make_study(repo)
    a = repo.save_analysis(sid, "report", {}, "fp", {"v": 1})
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.get(AnalysisRow, a).payload_json = {"v": 2}
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.delete(ses.get(AnalysisRow, a))
    assert repo.get_analysis(a)["payload"] == {"v": 1}


def test_comparisons_roundtrip_filter_and_dedupe(repo):
    sid, snap = make_study(repo)
    e1 = repo.save_evaluation("baseline", "validation", sid, snap.config_id,
                              _agg(), [], 0.0, True)
    e2 = repo.save_evaluation("validation", "validation", sid, snap.config_id,
                              _agg(), [], 0.0, True)
    c1 = repo.save_comparison(e1, e2, sid, {"seed": 1}, "cfp", {"summary": "s"})
    assert repo.save_comparison(e1, e2, sid, {"seed": 1}, "cfp", {"summary": "s"}) == c1
    c2 = repo.save_comparison(e2, e1, None, {"seed": 1}, "cfp2", {"summary": "t"})
    got = repo.get_comparison(c1)
    assert got["baseline_evaluation_id"] == e1 and got["candidate_evaluation_id"] == e2
    assert got["payload"] == {"summary": "s"} and got["study_id"] == sid
    assert [c["id"] for c in repo.list_comparisons()] == [c1, c2]
    assert [c["id"] for c in repo.list_comparisons(study_id=sid)] == [c1]
    with pytest.raises(KeyError):
        repo.get_comparison("nope")
    with pytest.raises(ImmutableRecordError):
        with repo.db.session() as ses:
            ses.get(ComparisonRow, c1).payload_json = {}


def test_everything_survives_a_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'r.db').as_posix()}"
    db = Database(url)
    db.create_all()
    repo = Repository(db)
    sid, _ = make_study(repo)
    a = repo.save_analysis(sid, "recommendations", {"seed": 0}, "fp", {"recs": [{"id": "r1"}]})
    db.dispose()
    repo2 = Repository(Database(url))
    assert repo2.get_analysis(a)["payload"] == {"recs": [{"id": "r1"}]}
    assert repo2.latest_analysis(sid, "recommendations")["id"] == a


def _agg():
    from ragoptima.evaluation.aggregate import AggregateResult
    return AggregateResult(n_cases=0, n_errors=0, metrics={}, sample_sizes={})
