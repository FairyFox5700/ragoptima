"""Repository over the SQLAlchemy models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import get_history

from ragoptima.config.snapshot import ConfigSnapshot
from ragoptima.datasets.model import DatasetVersion, TestCase
from ragoptima.evaluation.aggregate import AggregateResult
from ragoptima.evaluation.evaluators import CaseEvaluation
from ragoptima.optimization.engine import TrialRecord
from ragoptima.persistence.db import Database
from ragoptima.persistence.models import (
    AnalysisRow,
    ComparisonRow,
    ConfigSnapshotRow,
    DatasetVersionRow,
    EvaluationRow,
    ExportRow,
    StudyRow,
    TrialCaseRow,
    TrialRow,
)
from ragoptima.persistence.platform_models import DEFAULT_TENANT, ResourceOwnerRow


class ImmutableRecordError(RuntimeError):
    """Raised on any attempt to UPDATE or DELETE an immutable record."""


def _guard_immutable(model: type) -> None:
    @event.listens_for(model, "before_update")
    def _no_update(_m: Any, _c: Any, target: Any) -> None:
        raise ImmutableRecordError(f"{type(target).__name__} rows are immutable")

    @event.listens_for(model, "before_delete")
    def _no_delete(_m: Any, _c: Any, target: Any) -> None:
        raise ImmutableRecordError(f"{type(target).__name__} rows are immutable")


for _model in (ConfigSnapshotRow, DatasetVersionRow, TrialRow, TrialCaseRow, EvaluationRow,
               AnalysisRow, ComparisonRow):
    _guard_immutable(_model)

_ = get_history  # imported for downstream debugging helpers


def _study_dict(r: StudyRow) -> dict[str, Any]:
    return {
        "id": r.id, "name": r.name, "algorithm": r.algorithm, "status": r.status,
        "spec": r.spec_json, "baseline_config_id": r.baseline_config_id,
        "dataset_key": r.dataset_key, "simulated": r.simulated, "stop_reason": r.stop_reason,
        "summary": r.summary_json, "created_at": r.created_at.isoformat(),
    }


def _trial_dict(r: TrialRow) -> dict[str, Any]:
    return {
        "id": r.id, "study_id": r.study_id, "number": r.number, "state": r.state,
        "config_id": r.config_id, "config": r.config_json, "config_hash": r.config_hash,
        "partition": r.partition, "metrics": r.metrics_json, "score": r.score,
        "feasible": r.feasible, "violations": r.violations_json, "cost": r.cost,
        "cached": r.cached, "error": r.error, "created_at": r.created_at.isoformat(),
    }


def _analysis_dict(r: AnalysisRow) -> dict[str, Any]:
    return {"id": r.id, "study_id": r.study_id, "kind": r.kind, "fingerprint": r.fingerprint,
            "params": r.params_json, "payload": r.payload_json,
            "created_at": r.created_at.isoformat()}


def _comparison_dict(r: ComparisonRow) -> dict[str, Any]:
    return {"id": r.id, "study_id": r.study_id,
            "baseline_evaluation_id": r.baseline_evaluation_id,
            "candidate_evaluation_id": r.candidate_evaluation_id, "fingerprint": r.fingerprint,
            "params": r.params_json, "payload": r.payload_json,
            "created_at": r.created_at.isoformat()}


class Repository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------ config snapshots
    def save_snapshot(self, s: ConfigSnapshot) -> str:
        with self.db.session() as ses:
            if ses.get(ConfigSnapshotRow, s.config_id) is None:
                ses.add(ConfigSnapshotRow(
                    config_id=s.config_id, version=s.version, values_json=dict(s.values),
                    hash=s.hash, parent_id=s.parent_id, description=s.description,
                    created_at=s.created_at))
        return s.config_id

    @staticmethod
    def _snap(r: ConfigSnapshotRow) -> ConfigSnapshot:
        return ConfigSnapshot(config_id=r.config_id, version=r.version, values=r.values_json,
                              hash=r.hash, created_at=r.created_at, parent_id=r.parent_id,
                              description=r.description)

    def get_snapshot(self, config_id: str) -> ConfigSnapshot:
        with self.db.session() as ses:
            row = ses.get(ConfigSnapshotRow, config_id)
            if row is None:
                raise KeyError(config_id)
            return self._snap(row)

    def snapshot_history(self, config_id: str) -> list[ConfigSnapshot]:
        chain: list[ConfigSnapshot] = []
        cur: str | None = config_id
        while cur:
            s = self.get_snapshot(cur)
            chain.append(s)
            cur = s.parent_id
        return list(reversed(chain))

    def list_snapshots(self) -> list[ConfigSnapshot]:
        with self.db.session() as ses:
            rows = ses.scalars(select(ConfigSnapshotRow).order_by(ConfigSnapshotRow.created_at)).all()
            return [self._snap(r) for r in rows]

    def export_snapshot(self, config_id: str, fmt: str) -> str:
        s = self.get_snapshot(config_id)
        if fmt == "json":
            return s.to_json()
        if fmt == "yaml":
            return s.to_yaml()
        raise ValueError(f"unsupported export format {fmt!r}; use json or yaml")

    # ------------------------------------------------------------ dataset versions
    def save_dataset_version(self, dv: DatasetVersion) -> str:
        with self.db.session() as ses:
            if ses.get(DatasetVersionRow, dv.content_hash) is None:
                ses.add(DatasetVersionRow(
                    content_hash=dv.content_hash, name=dv.name, version=dv.version,
                    cases_json=[c.model_dump(mode="json") for c in dv.cases],
                    partitions_json={k: list(v) for k, v in dv.partitions.items()}))
        return dv.content_hash

    def get_dataset_version(self, key: str) -> DatasetVersion:
        with self.db.session() as ses:
            r = ses.get(DatasetVersionRow, key)
            if r is None:
                raise KeyError(key)
            return DatasetVersion.create(
                r.name, [TestCase.model_validate(c) for c in r.cases_json],
                r.partitions_json, version=r.version)

    # ------------------------------------------------------------ studies
    def create_study(self, name: str, algorithm: str, spec: dict[str, Any],
                     baseline_config_id: str, dataset_key: str, simulated: bool) -> str:
        with self.db.session() as ses:
            row = StudyRow(name=name, algorithm=algorithm, spec_json=spec,
                           baseline_config_id=baseline_config_id, dataset_key=dataset_key,
                           simulated=simulated, status="created")
            ses.add(row)
            ses.flush()
            return row.id

    def get_study(self, study_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            row = ses.get(StudyRow, study_id)
            if row is None:
                raise KeyError(study_id)
            return _study_dict(row)

    def list_studies(self) -> list[dict[str, Any]]:
        with self.db.session() as ses:
            return [_study_dict(r) for r in
                    ses.scalars(select(StudyRow).order_by(StudyRow.created_at)).all()]

    STUDY_SORT = ("created_at", "updated_at", "name", "status")

    def list_studies_page(self, *, tenant_id: str | None, status: str | None = None,
                          algorithm: str | None = None, q: str | None = None,
                          sort: str = "created_at", descending: bool = True, limit: int = 50,
                          offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """One page of studies, newest first by default.

        ``tenant_id`` restricts to the studies that tenant owns (a study without an ownership
        row belongs to the ``default`` tenant); ``None`` lists every tenant's studies (platform
        admins only - the caller decides). Items carry the study metadata and a compact result
        summary, never trial rows, the full spec or any per-case data."""
        from sqlalchemy import and_

        if sort not in self.STUDY_SORT:
            raise ValueError(f"cannot sort by {sort!r}; choose from {sorted(self.STUDY_SORT)}")
        owner = ResourceOwnerRow
        stmt = select(StudyRow, func.coalesce(owner.tenant_id, DEFAULT_TENANT)).outerjoin(
            owner, and_(owner.resource_type == "study", owner.resource_id == StudyRow.id))
        if tenant_id is not None:
            stmt = stmt.where(func.coalesce(owner.tenant_id, DEFAULT_TENANT) == tenant_id)
        if status:
            stmt = stmt.where(StudyRow.status == status)
        if algorithm:
            stmt = stmt.where(StudyRow.algorithm == algorithm)
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            stmt = stmt.where(StudyRow.name.ilike(like, escape="\\"))
        col = getattr(StudyRow, sort)
        ordered = stmt.order_by(col.desc() if descending else col.asc(), StudyRow.id)
        with self.db.session() as ses:
            total = int(ses.scalar(select(func.count()).select_from(
                stmt.order_by(None).subquery())) or 0)
            rows = ses.execute(ordered.limit(limit).offset(offset)).all()
            ids = [r.id for r, _ in rows]
            counts = dict(ses.execute(select(TrialRow.study_id, func.count()).where(
                TrialRow.study_id.in_(ids)).group_by(TrialRow.study_id)).all()) if ids else {}
            items = []
            for r, owner_tenant in rows:
                summ = r.summary_json or {}
                spec = r.spec_json or {}
                resolved = spec.get("resolved") or {}
                items.append({
                    "id": r.id, "name": r.name, "algorithm": r.algorithm, "status": r.status,
                    "stop_reason": r.stop_reason, "simulated": r.simulated,
                    "tenant_id": owner_tenant,
                    "created_at": r.created_at.isoformat(), "updated_at": r.updated_at.isoformat(),
                    "n_trials": int(counts.get(r.id, 0)),
                    "application_id": resolved.get("application_id"),
                    "dataset_id": resolved.get("dataset_id"),
                    "dataset_version": resolved.get("dataset_version"),
                    "search_space_id": resolved.get("search_space_id"),
                    "baseline_score": summ.get("baseline_score"),
                    "winner_validation_score": summ.get("winner_validation_score"),
                    "holdout_improvement": summ.get("holdout_improvement"),
                    "verdict": (summ.get("verdict") or {}).get("level"),
                    "links": {"self": f"/api/optimization/{r.id}",
                              "report": f"/api/reports/{r.id}"}})
        return items, total

    def set_study_status(self, study_id: str, status: str, stop_reason: str | None = None,
                         summary: dict[str, Any] | None = None) -> None:
        with self.db.session() as ses:
            row = ses.get(StudyRow, study_id)
            if row is None:
                raise KeyError(study_id)
            row.status = status
            if stop_reason is not None:
                row.stop_reason = stop_reason
            if summary is not None:
                row.summary_json = summary
            row.updated_at = datetime.now(UTC)

    # ------------------------------------------------------------ trials
    def _exists(self, ses: Session, study_id: str, number: int) -> bool:
        count = ses.scalar(select(func.count()).select_from(TrialRow).where(
            TrialRow.study_id == study_id, TrialRow.number == number))
        return (count or 0) > 0

    def add_trial(self, study_id: str, rec: TrialRecord, partition: str, config_id: str | None,
                  case_evaluations: list[CaseEvaluation]) -> None:
        with self.db.session() as ses:
            if self._exists(ses, study_id, rec.trial_id):
                raise ValueError(f"trial {rec.trial_id} already recorded for study {study_id}")
            row = TrialRow(
                study_id=study_id, number=rec.trial_id, state="partial" if rec.partial else "complete", config_id=config_id,
                config_json=rec.config, config_hash=rec.config_hash, partition=partition,
                metrics_json=rec.metrics, score=rec.score, feasible=rec.feasible,
                violations_json=rec.violations, cost=rec.cost, cached=rec.cached)
            ses.add(row)
            ses.flush()
            for ce in case_evaluations:
                ses.add(TrialCaseRow(trial_id=row.id, case_id=ce.case_id,
                                     result_json=ce.model_dump(mode="json")))

    def add_failed_trial(self, study_id: str, number: int, reason: str,
                         config: dict[str, Any] | None = None) -> None:
        with self.db.session() as ses:
            if self._exists(ses, study_id, number):
                raise ValueError(f"trial {number} already recorded for study {study_id}")
            ses.add(TrialRow(study_id=study_id, number=number, state="failed",
                             config_json=config or {}, metrics_json={}, score=None,
                             feasible=False, violations_json=[], error=reason))

    def list_trials(self, study_id: str, state: str | None = None, sort: str = "number",
                    descending: bool = False, limit: int | None = None,
                    offset: int = 0) -> list[dict[str, Any]]:
        cols = {"number": TrialRow.number, "score": TrialRow.score, "cost": TrialRow.cost,
                "created_at": TrialRow.created_at}
        if sort not in cols:
            raise ValueError(f"cannot sort by {sort!r}; choose from {sorted(cols)}")
        q = select(TrialRow).where(TrialRow.study_id == study_id)
        if state:
            q = q.where(TrialRow.state == state)
        col = cols[sort]
        q = q.order_by(col.desc() if descending else col.asc(), TrialRow.number)
        if limit is not None:
            q = q.limit(limit).offset(offset)
        with self.db.session() as ses:
            return [_trial_dict(r) for r in ses.scalars(q).all()]

    def count_trials(self, study_id: str, state: str | None = None) -> int:
        q = select(func.count()).select_from(TrialRow).where(TrialRow.study_id == study_id)
        if state:
            q = q.where(TrialRow.state == state)
        with self.db.session() as ses:
            return int(ses.scalar(q) or 0)

    # ------------------------------------------------------------ evaluations
    def save_evaluation(self, kind: str, partition: str, study_id: str | None, config_id: str,
                        aggregate: AggregateResult, case_evaluations: list[CaseEvaluation],
                        cost: float, simulated: bool) -> str:
        with self.db.session() as ses:
            row = EvaluationRow(
                kind=kind, partition=partition, study_id=study_id, config_id=config_id,
                aggregate_json=aggregate.model_dump(mode="json"),
                cases_json=[c.model_dump(mode="json") for c in case_evaluations],
                cost=cost, simulated=simulated)
            ses.add(row)
            ses.flush()
            return row.id

    @staticmethod
    def _eval(r: EvaluationRow) -> dict[str, Any]:
        return {
            "id": r.id, "kind": r.kind, "partition": r.partition, "study_id": r.study_id,
            "config_id": r.config_id, "aggregate": AggregateResult.model_validate(r.aggregate_json),
            "case_evaluations": [CaseEvaluation.model_validate(c) for c in r.cases_json],
            "cost": r.cost, "simulated": r.simulated, "created_at": r.created_at.isoformat(),
        }

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            r = ses.get(EvaluationRow, evaluation_id)
            if r is None:
                raise KeyError(evaluation_id)
            return self._eval(r)

    def list_evaluations(self, study_id: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        q = select(EvaluationRow).order_by(EvaluationRow.created_at)
        if study_id:
            q = q.where(EvaluationRow.study_id == study_id)
        if kind:
            q = q.where(EvaluationRow.kind == kind)
        with self.db.session() as ses:
            return [self._eval(r) for r in ses.scalars(q).all()]

    # ------------------------------------------------------------ exports
    def save_export(self, study_id: str, config_id: str, fmt: str, approved_by: str,
                    holdout_evaluation_id: str | None, payload: str) -> str:
        with self.db.session() as ses:
            row = ExportRow(study_id=study_id, config_id=config_id, fmt=fmt,
                            approved_by=approved_by,
                            holdout_evaluation_id=holdout_evaluation_id, payload=payload)
            ses.add(row)
            ses.flush()
            return row.id

    # ------------------------------------------------------------ analysis results
    def save_analysis(self, study_id: str, kind: str, params: dict[str, Any], fingerprint: str,
                      payload: dict[str, Any]) -> str:
        """Store an analytics result; idempotent per (study, kind, fingerprint)."""
        with self.db.session() as ses:
            existing = ses.scalar(select(AnalysisRow).where(
                AnalysisRow.study_id == study_id, AnalysisRow.kind == kind,
                AnalysisRow.fingerprint == fingerprint))
            if existing is not None:
                return existing.id
            row = AnalysisRow(study_id=study_id, kind=kind, fingerprint=fingerprint,
                              params_json=params, payload_json=payload)
            ses.add(row)
            ses.flush()
            return row.id

    def get_analysis(self, analysis_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            row = ses.get(AnalysisRow, analysis_id)
            if row is None:
                raise KeyError(analysis_id)
            return _analysis_dict(row)

    def find_analysis(self, study_id: str, kind: str, fingerprint: str) -> dict[str, Any] | None:
        with self.db.session() as ses:
            row = ses.scalar(select(AnalysisRow).where(
                AnalysisRow.study_id == study_id, AnalysisRow.kind == kind,
                AnalysisRow.fingerprint == fingerprint))
            return _analysis_dict(row) if row is not None else None

    def list_analyses(self, study_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        q = select(AnalysisRow).where(AnalysisRow.study_id == study_id).order_by(
            AnalysisRow.created_at, AnalysisRow.id)
        if kind:
            q = q.where(AnalysisRow.kind == kind)
        with self.db.session() as ses:
            return [_analysis_dict(r) for r in ses.scalars(q).all()]

    def latest_analysis(self, study_id: str, kind: str) -> dict[str, Any] | None:
        rows = self.list_analyses(study_id, kind)
        return rows[-1] if rows else None

    # ------------------------------------------------------------ comparisons
    def save_comparison(self, baseline_evaluation_id: str, candidate_evaluation_id: str,
                        study_id: str | None, params: dict[str, Any], fingerprint: str,
                        payload: dict[str, Any]) -> str:
        with self.db.session() as ses:
            existing = ses.scalar(select(ComparisonRow).where(
                ComparisonRow.baseline_evaluation_id == baseline_evaluation_id,
                ComparisonRow.candidate_evaluation_id == candidate_evaluation_id,
                ComparisonRow.fingerprint == fingerprint))
            if existing is not None:
                return existing.id
            row = ComparisonRow(
                study_id=study_id, baseline_evaluation_id=baseline_evaluation_id,
                candidate_evaluation_id=candidate_evaluation_id, fingerprint=fingerprint,
                params_json=params, payload_json=payload)
            ses.add(row)
            ses.flush()
            return row.id

    def get_comparison(self, comparison_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            row = ses.get(ComparisonRow, comparison_id)
            if row is None:
                raise KeyError(comparison_id)
            return _comparison_dict(row)

    def list_comparisons(self, study_id: str | None = None) -> list[dict[str, Any]]:
        q = select(ComparisonRow).order_by(ComparisonRow.created_at, ComparisonRow.id)
        if study_id:
            q = q.where(ComparisonRow.study_id == study_id)
        with self.db.session() as ses:
            return [_comparison_dict(r) for r in ses.scalars(q).all()]
