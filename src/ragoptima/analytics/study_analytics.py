"""Study-level analytics: run an analysis on a persisted study's trials, store it, serve it again.

* Inputs are the study's *trial rows* (all train partition) - the holdout is not reachable from
  here, and the trial table refuses holdout rows if one ever appears.
* Results are deterministic functions of (trial set, objectives, parameters, seed), so they are
  stored once per fingerprint and identical requests are answered from storage.
* Nothing here calls the adapter, runs an evaluation or feeds anything back into an optimizer.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

from ragoptima.analytics.correlation import correlation_analysis
from ragoptima.analytics.experiments import compare_experiments
from ragoptima.analytics.importance import parameter_importance
from ragoptima.analytics.interactions import interaction_analysis
from ragoptima.analytics.recommendations import build_recommendations
from ragoptima.analytics.regression import RegressionConfig
from ragoptima.analytics.sensitivity import sensitivity_analysis
from ragoptima.analytics.tradeoffs import analyze_tradeoffs
from ragoptima.analytics.trial_table import build_trial_table
from ragoptima.config.registry import ConfigurationRegistry, RegistryDefinition
from ragoptima.optimization.objectives import ObjectiveSet
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.persistence.repository import Repository

ANALYSIS_KINDS = ("importance", "sensitivity", "correlations", "interactions", "tradeoffs",
                  "recommendations")
DATA_SCOPE = "train-partition trials only"


class StudyNotAnalysable(ValueError):
    """The study has no optimization spec / objectives to analyse against."""


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


def _sampling(algorithm: str) -> str:
    return {"tpe": "adaptive", "nsga2": "adaptive", "grid": "systematic"}.get(algorithm, "random")


class StudyAnalytics:
    def __init__(self, repo: Repository, registry: ConfigurationRegistry,
                 categories: Mapping[str, str] | None = None) -> None:
        self.repo = repo
        self.registry = registry
        self.categories = dict(categories or {})

    # ------------------------------------------------------------------ inputs
    def _inputs(self, study_id: str) -> dict[str, Any]:
        study = self.repo.get_study(study_id)  # KeyError for unknown studies
        spec = study["spec"] or {}
        if "objectives" not in spec or "search_space" not in spec:
            raise StudyNotAnalysable(f"study {study_id} has no optimization spec to analyse")
        trials = self.repo.list_trials(study_id)
        objectives = ObjectiveSet.model_validate(spec["objectives"])
        registry = self._study_registry(spec)
        summary = study.get("summary") or {}
        return {
            "study": study, "trials": trials, "objectives": objectives,
            "space": SearchSpace.model_validate(spec["search_space"]),
            "registry": registry,
            "baseline": dict(self.repo.get_snapshot(study["baseline_config_id"]).values),
            "baseline_score": summary.get("baseline_score"),
            "sampling": _sampling(study["algorithm"]),
        }

    def _study_registry(self, spec: Mapping[str, Any]) -> ConfigurationRegistry:
        """The registry the study actually ran with: for a registered application that is the
        application's own (recorded in the study's ``resolved`` block), else the default."""
        recorded = (spec.get("resolved") or {}).get("registry")
        if recorded:
            try:
                return ConfigurationRegistry.from_definition(
                    RegistryDefinition.model_validate(recorded))
            except (ValueError, KeyError):  # pragma: no cover - fall back to the shared registry
                return self.registry
        return self.registry

    @staticmethod
    def _trial_fingerprint(trials: list[dict[str, Any]], objectives: ObjectiveSet) -> str:
        rows = [[t["number"], t["state"], t["config_hash"], t["score"], t["feasible"], t["cached"],
                 t["partition"], sorted((t["metrics"] or {}).items())] for t in trials]
        return _sha({"trials": rows, "objectives": objectives.model_dump(mode="json")})

    # ------------------------------------------------------------------ single analyses
    def run(self, study_id: str, kind: str, *, target: str = "score", min_samples: int = 30,
            seed: int = 0, refresh: bool = False) -> dict[str, Any]:
        if kind not in ANALYSIS_KINDS:
            raise ValueError(f"unknown analysis {kind!r}; choose from {list(ANALYSIS_KINDS)}")
        inp = self._inputs(study_id)
        params = {"target": target, "min_samples": min_samples, "seed": seed}
        fp = _sha({"kind": kind, "params": params,
                   "inputs": self._trial_fingerprint(inp["trials"], inp["objectives"])})
        if not refresh:
            hit = self.repo.find_analysis(study_id, kind, fp)
            if hit is not None:
                return self._envelope(hit, cached=True)
        payload = self._compute(kind, inp, target, min_samples, seed)
        payload["meta"] = {
            "study_id": study_id, "kind": kind, "target": target, "seed": seed,
            "min_samples": min_samples, "sampling": inp["sampling"], "data_scope": DATA_SCOPE,
            "n_trials_total": len(inp["trials"]), "fingerprint": fp}
        aid = self.repo.save_analysis(study_id, kind, params, fp, payload)
        return self._envelope(self.repo.get_analysis(aid), cached=False)

    @staticmethod
    def _envelope(row: Mapping[str, Any], cached: bool) -> dict[str, Any]:
        return {"analysis_id": row["id"], "study_id": row["study_id"], "kind": row["kind"],
                "cached": cached, "created_at": row["created_at"], "params": row["params"],
                "result": row["payload"]}

    def _compute(self, kind: str, inp: Mapping[str, Any], target: str, min_samples: int,
                 seed: int) -> dict[str, Any]:
        trials = inp["trials"]
        objectives: ObjectiveSet = inp["objectives"]
        out: BaseModel
        if kind == "recommendations":
            out = build_recommendations(
                trials, [], inp["registry"], objectives, space=inp["space"],
                baseline_config=inp["baseline"], baseline_score=inp["baseline_score"],
                seed=seed, min_samples=min_samples, sampling=inp["sampling"], target=target)
            return out.model_dump(mode="json")
        table = build_trial_table(trials, inp["registry"], target=target)
        if kind == "importance":
            out = parameter_importance(table, seed=seed, min_samples=min_samples,
                                       sampling=inp["sampling"])
        elif kind == "sensitivity":
            out = sensitivity_analysis(table, seed=seed, min_samples=min_samples)
        elif kind == "correlations":
            out = correlation_analysis(
                table, seed=seed, min_samples=min_samples,
                directions={o.metric: 1 if o.direction.value == "maximize" else -1
                            for o in objectives.objectives},
                metrics=[*objectives.metrics, target] if target != "score" else objectives.metrics)
        elif kind == "interactions":
            out = interaction_analysis(table, seed=seed, min_samples=min_samples)
        else:  # tradeoffs: always on the scalar score table so every objective metric is present
            score_table = table if target == "score" else build_trial_table(
                trials, inp["registry"], target="score")
            out = analyze_tradeoffs(score_table, objectives)
        return out.model_dump(mode="json")

    # ------------------------------------------------------------------ composed report
    def report(self, study_id: str, study_report: Callable[[str], dict[str, Any]], *,
               min_samples: int = 30, seed: int = 0, refresh: bool = False) -> dict[str, Any]:
        """Study report + every analysis, stored as one versioned document. The analytics sections
        are train-only; the embedded study report keeps its own (single) holdout evaluation."""
        inp = self._inputs(study_id)
        parts = {k: self.run(study_id, k, min_samples=min_samples, seed=seed, refresh=refresh)
                 for k in ANALYSIS_KINDS}
        base = study_report(study_id)
        fp = _sha({"parts": {k: v["analysis_id"] for k, v in parts.items()},
                   "study": inp["study"].get("summary"), "status": inp["study"]["status"]})
        params = {"min_samples": min_samples, "seed": seed}
        if not refresh:
            hit = self.repo.find_analysis(study_id, "report", fp)
            if hit is not None:
                return self._envelope(hit, cached=True)
        payload = {
            "study_report": base,
            "analytics": {k: v["result"] for k, v in parts.items()},
            "analysis_ids": {k: v["analysis_id"] for k, v in parts.items()},
            "data_scopes": {
                "analytics": DATA_SCOPE,
                "study_report": "includes the study's single final holdout evaluation (if any); "
                                "never used by the analytics or recommendations",
            },
            "limitations": [
                "Importance, sensitivity, correlation, interaction and trade-off results are "
                "associations within the sampled trials, not causal effects.",
                "Recommendations are hypotheses to test in a follow-up study; none has been "
                "validated on holdout data.",
                *base.get("limitations", []),
            ],
        }
        aid = self.repo.save_analysis(study_id, "report", params, fp, payload)
        return self._envelope(self.repo.get_analysis(aid), cached=False)

    def get_analysis(self, analysis_id: str) -> dict[str, Any]:
        return self._envelope(self.repo.get_analysis(analysis_id), cached=True)

    def latest_report(self, study_id: str) -> dict[str, Any] | None:
        self.repo.get_study(study_id)
        row = self.repo.latest_analysis(study_id, "report")
        return self._envelope(row, cached=True) if row else None

    def list_analyses(self, study_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        self.repo.get_study(study_id)
        return [{"analysis_id": r["id"], "kind": r["kind"], "params": r["params"],
                 "created_at": r["created_at"], "fingerprint": r["fingerprint"]}
                for r in self.repo.list_analyses(study_id, kind)]

    # ------------------------------------------------------------------ comparisons
    def compare(self, baseline_evaluation_id: str, candidate_evaluation_id: str, *, seed: int = 0,
                min_pairs: int = 20, confidence: float = 0.95,
                regression: RegressionConfig | None = None,
                by_category: bool = False) -> dict[str, Any]:
        base = self.repo.get_evaluation(baseline_evaluation_id)  # KeyError if unknown
        cand = self.repo.get_evaluation(candidate_evaluation_id)
        params: dict[str, Any] = {
            "seed": seed, "min_pairs": min_pairs, "confidence": confidence,
            "by_category": by_category,
            "regression": regression.model_dump(mode="json") if regression else None}
        fp = _sha(params)
        study_id = base["study_id"] if base["study_id"] == cand["study_id"] else None
        for row in self.repo.list_comparisons(study_id):
            if (row["baseline_evaluation_id"], row["candidate_evaluation_id"],
                    row["fingerprint"]) == (baseline_evaluation_id, candidate_evaluation_id, fp):
                return self._comparison_envelope(row, cached=True)
        cmp = compare_experiments(
            base, cand,
            baseline_config=dict(self.repo.get_snapshot(base["config_id"]).values),
            candidate_config=dict(self.repo.get_snapshot(cand["config_id"]).values),
            seed=seed, min_pairs=min_pairs, confidence=confidence, regression=regression,
            groups=self._categories_for(base) if by_category else None)
        if base["partition"] == "holdout":
            cmp.warnings.append(
                "Holdout evaluations: this comparison is a descriptive read of results that "
                "already exist; no new holdout evaluation was run and none may be used to revisit "
                "model selection.")
        payload = cmp.model_dump(mode="json")
        cid = self.repo.save_comparison(baseline_evaluation_id, candidate_evaluation_id, study_id,
                                        params, fp, payload)
        return self._comparison_envelope(self.repo.get_comparison(cid), cached=False)

    def _categories_for(self, evaluation: Mapping[str, Any]) -> dict[str, str]:
        """case id -> category (metadata only) for the dataset the evaluation's study used."""
        cats = dict(self.categories)
        sid = evaluation.get("study_id")
        if sid:
            try:
                dv = self.repo.get_dataset_version(self.repo.get_study(sid)["dataset_key"])
                cats.update({c.id: c.category for c in dv.cases})
            except KeyError:
                pass
        return cats

    @staticmethod
    def _comparison_envelope(row: Mapping[str, Any], cached: bool) -> dict[str, Any]:
        return {"comparison_id": row["id"], "study_id": row["study_id"], "cached": cached,
                "created_at": row["created_at"], "params": row["params"], **row["payload"]}

    def get_comparison(self, comparison_id: str) -> dict[str, Any]:
        return self._comparison_envelope(self.repo.get_comparison(comparison_id), cached=True)

    def list_comparisons(self, study_id: str | None = None) -> list[dict[str, Any]]:
        return [{"comparison_id": r["id"], "study_id": r["study_id"],
                 "baseline_evaluation_id": r["baseline_evaluation_id"],
                 "candidate_evaluation_id": r["candidate_evaluation_id"],
                 "summary": r["payload"].get("summary"), "created_at": r["created_at"]}
                for r in self.repo.list_comparisons(study_id)]
