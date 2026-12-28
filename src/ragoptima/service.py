"""Optimization service: the autonomous loop and its safe-guards.

Pipeline (spec sections 8, 12, 14):

1. validate the search space against the registry and adapter capabilities (before any spend)
2. baseline evaluation on the *train* partition (persisted, cost charged to the budget)
3. loop: suggest -> (cache | execute on train) -> evaluate -> persist -> tell optimizer,
   until a hard budget / stopping criterion fires
4. shortlist the best trials, re-evaluate the shortlist on the *validation* partition and pick
   the winner there (train scores are optimistic because the optimizer chased them)
5. evaluate winner and baseline on the *holdout* partition exactly once, through the audited
   accessor; those numbers never feed back into any selection
6. report + export (export needs a holdout evaluation and explicit human approval; it never
   applies anything to a production system)

By default the service runs the built-in simulated application and dataset. A service built with
:meth:`OptimizationService.for_target` runs a *registered* application (its own adapter and
registry), an imported dataset version and, optionally, a saved search space: step 1 then also
checks the application's real capabilities, the base configuration and the dataset partitions,
and a baseline the application cannot answer stops the study before any trial. The train /
validation / holdout protocol above is identical in both modes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ragoptima.adapters.base import AdapterError, RAGAdapter
from ragoptima.analytics.comparison import (
    RegressionThresholds,
    compare_runs,
    config_diff,
    detect_regressions,
)
from ragoptima.analytics.pareto import pareto_front
from ragoptima.analytics.regression import RegressionConfig, RegressionDetector
from ragoptima.analytics.study_analytics import StudyAnalytics
from ragoptima.analytics.verdict import build_verdict
from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.config.snapshot import ConfigSnapshot, hash_values
from ragoptima.datasets.model import PartitionedDataset, TestCase
from ragoptima.evaluation.evaluators import PricingTable, default_evaluators
from ragoptima.experiments.runner import ExperimentResult, ExperimentRunner
from ragoptima.optimization.budget import Budget, StopReason
from ragoptima.optimization.engine import (
    Algorithm,
    OptimizationEngine,
    TrialRecord,
    create_engine,
)
from ragoptima.optimization.objectives import ObjectiveSet
from ragoptima.optimization.prompt_optimizer import (
    PromptCandidate,
    PromptOptimizationResult,
    get_prompt_optimizer,
)
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.optimization.search_space_analysis import analyze_search_space
from ragoptima.persistence.repository import Repository
from ragoptima.synthetic.corpus import SIMULATION_NOTICE, SyntheticWorld
from ragoptima.targets import StudyTarget, TargetSelection

log = logging.getLogger("ragoptima.service")

EXPORT_NOTICE = ("Configuration exported only; it was not applied to any production system. "
                 "Applying it is a manual, separately approved step.")


class ExportRefused(RuntimeError):
    """Export blocked by a governance rule (no holdout validation / no human approval)."""


class OptimizationSpec(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "optimization"
    algorithm: Algorithm = Algorithm.TPE
    search_space: SearchSpace
    objectives: ObjectiveSet
    budget: Budget
    seed: int = 0
    top_n_for_validation: int = Field(default=3, ge=1, le=20)
    base_config: dict[str, Any] | None = None
    regression_thresholds: RegressionThresholds = Field(default_factory=RegressionThresholds)
    # Optional richer detector (per-metric rules, bootstrap confirmation, slices). When set it
    # replaces the point-estimate thresholds for the holdout regression check.
    regression_config: RegressionConfig | None = None
    # Optional ids of a registered application / imported dataset / saved search space (see
    # ``ragoptima.targets``). ``None`` = the built-in simulated demo. ``resolved`` is filled in by
    # the service with what the ids resolved to (reproducibility record, also used by analytics).
    target: TargetSelection | None = None
    resolved: dict[str, Any] | None = None


class OptimizationResult(BaseModel):
    study_id: str
    status: str
    stop_reason: str | None
    n_trials: int
    baseline_score: float
    best_score: float | None
    improvement: float | None
    baseline_config: dict[str, Any]
    winner_config: dict[str, Any] | None
    winner_config_id: str | None = None
    selected_on: str
    total_search_cost: float
    holdout_improvement: float | None = None
    simulated: bool


class OptimizationService:
    def __init__(
        self,
        world: SyntheticWorld,
        repo: Repository,
        adapter_factory: Callable[[SyntheticWorld], RAGAdapter] | None,
        optuna_storage_dir: Path | str | None = None,
        pricing: PricingTable | None = None,
        registry: ConfigurationRegistry | None = None,
        k: int = 5,
        optuna_storage_url: str | None = None,
        target: StudyTarget | None = None,
    ) -> None:
        self.world = world
        self.repo = repo
        self.target = target
        self.pricing = pricing or PricingTable()
        if target is not None:
            # a registered application / imported dataset: the application's own registry and
            # adapter (already connected) and the dataset version the study will use
            self.registry = target.registry
            self.adapter = target.adapter
            self.dataset = target.dataset
        else:
            if adapter_factory is None:
                raise ValueError("adapter_factory is required without a resolved target")
            self.registry = registry or default_registry()
            self.adapter = adapter_factory(world)
            self.dataset = world.dataset
        self.runner = ExperimentRunner(self.adapter, default_evaluators(), self.pricing, k=k)
        self.partitioned = PartitionedDataset(self.dataset)
        self.optuna_storage_dir = Path(optuna_storage_dir) if optuna_storage_dir else None
        # Shared Optuna storage (e.g. a dedicated PostgreSQL database) lets any worker resume
        # any study. It must NOT be the application database: Optuna owns its own tables.
        self.optuna_storage_url = optuna_storage_url
        self.simulated = bool(self.adapter.get_capabilities().simulated)
        self.repo.save_dataset_version(self.dataset)
        # Metadata only (case id -> category): used for per-slice regression checks; never the
        # questions/answers, and not routed through the audited holdout accessor on purpose.
        self.analytics = StudyAnalytics(
            self.repo, self.registry, {c.id: c.category for c in self.dataset.cases})
        self._engine: OptimizationEngine | None = None
        self._cancel = False

    # ------------------------------------------------------------ helpers
    def for_target(self, target: StudyTarget) -> OptimizationService:
        """A service over a resolved registered target, sharing this service's repository,
        pricing and Optuna storage. Never share the result between threads (the adapter is
        stateful); call :meth:`close` when finished."""
        return OptimizationService(
            world=self.world, repo=self.repo, adapter_factory=None,
            optuna_storage_dir=self.optuna_storage_dir, pricing=self.pricing,
            k=self.runner.k, optuna_storage_url=self.optuna_storage_url, target=target)

    def close(self) -> None:
        """Release adapter resources (pooled HTTP connections of a black-box connector)."""
        closer = getattr(self.adapter, "close", None)
        if callable(closer):
            closer()

    def cancel(self) -> None:
        self._cancel = True
        if self._engine is not None:
            self._engine.cancel()

    def baseline_snapshot(self, config: Mapping[str, Any] | None = None) -> ConfigSnapshot:
        snap = ConfigSnapshot.create(self.registry, config or self.registry.defaults(),
                                     description="baseline (current configuration)")
        self.repo.save_snapshot(snap)
        return snap

    def _storage_url(self, study_id: str) -> str | None:
        if self.optuna_storage_url:
            return self.optuna_storage_url
        if self.optuna_storage_dir is None:
            return None
        self.optuna_storage_dir.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(self.optuna_storage_dir / f'optuna_{study_id}.db').as_posix()}"

    def _optimization_cases(self) -> tuple[list[TestCase], list[TestCase]]:
        view = self.partitioned.optimization_view()  # holdout is not reachable from here
        return list(view.train()), list(view.validation())

    def _run(self, config: Mapping[str, Any], cases: list[TestCase],
             cost_limit: float | None = None) -> ExperimentResult:
        return self.runner.run(config, cases, cost_limit=cost_limit)

    # ------------------------------------------------------------ baseline
    def run_baseline(self, study_id: str | None = None,
                     config: Mapping[str, Any] | None = None) -> dict[str, Any]:
        snap = self.baseline_snapshot(config)
        train, _ = self._optimization_cases()
        res = self._run(snap.values, train)
        eid = self.repo.save_evaluation(
            kind="baseline", partition="train", study_id=study_id, config_id=snap.config_id,
            aggregate=res.aggregate, case_evaluations=res.case_evaluations, cost=res.cost,
            simulated=res.simulated)
        if res.failed and self.target is not None:
            # a registered application that cannot answer its own baseline: stop before any
            # trial is paid for (the failed evaluation stays on record as evidence)
            if study_id is not None:
                self.repo.set_study_status(study_id, "failed", stop_reason="baseline_failed")
            raise AdapterError(f"baseline evaluation failed: {res.failure_reason}")
        return self.repo.get_evaluation(eid)

    # ------------------------------------------------------------ main entry points
    def run_optimization(self, spec: OptimizationSpec,
                         on_trial: Callable[[dict[str, Any]], None] | None = None,
                         on_study_created: Callable[[str], None] | None = None,
                         ) -> OptimizationResult:
        base_cfg = spec.base_config or (dict(self.target.base_config) if self.target is not None
                                        else self.registry.defaults())
        spec = self._preflight(spec, base_cfg)  # everything that can be refused before any spend
        snap = self.baseline_snapshot(base_cfg)
        study_id = self.repo.create_study(
            name=spec.name, algorithm=spec.algorithm.value, spec=spec.model_dump(mode="json"),
            baseline_config_id=snap.config_id, dataset_key=self.dataset.content_hash,
            simulated=self.simulated)
        if on_study_created is not None:  # lets a job runner persist the id before any spend
            on_study_created(study_id)
        baseline_eval = self.run_baseline(study_id=study_id, config=snap.values)
        self._check_cost_enforceable(study_id, spec, baseline_eval)
        return self._search_and_finalize(study_id, spec, snap, baseline_eval, on_trial)

    def _preflight(self, spec: OptimizationSpec, base_cfg: Mapping[str, Any]) -> OptimizationSpec:
        """Validate search space, baseline configuration, dataset partitions and (for a
        registered application) the application's real capabilities - *before* any spend.
        An unsupported parameter is a refusal, never something that is silently not applied."""
        caps = self.adapter.get_capabilities()
        errors = spec.search_space.validate(self.registry, supported=set(caps.supported_parameters))
        if self.target is None:
            if errors:
                raise ValueError("invalid search space: " + "; ".join(errors))
            return spec
        analysis = analyze_search_space(spec.search_space, self.registry, caps, base_cfg)
        errors = [*errors, *(e for e in analysis.errors if e not in errors)]
        for pid in spec.search_space.parameters:
            if self.registry.has(pid):
                continue
            # not part of this application's own parameter set: say *why*, not just "unknown"
            errors = [e for e in errors if e != f"{pid}: unknown parameter"]
            if pid in caps.unsupported_parameters:
                why = caps.unsupported_reasons.get(pid, "it is not configurable in this application")
                errors.append(f"{pid}: not supported by this application ({why}); it cannot be "
                              "optimized through this integration")
            else:
                errors.append(f"{pid}: unknown parameter")
        if errors:
            raise ValueError("invalid search space: " + "; ".join(errors))
        base_errors = [f"{k}: not supported by this application"
                       for k in sorted(base_cfg) if k not in caps.supported_parameters]
        if not base_errors:
            outcome = self.adapter.validate_configuration(base_cfg)
            base_errors = list(outcome.errors) if not outcome.valid else []
        if base_errors:
            raise ValueError("invalid base configuration: " + "; ".join(base_errors))
        for part in ("train", "validation", "holdout"):
            if not self.dataset.partitions.get(part):
                raise ValueError(
                    f"dataset version has no cases in the {part!r} partition; optimization "
                    "needs train (optimizer feedback), validation (selection) and holdout "
                    "(one final check)")
        warnings = list(self.target.warnings) + list(analysis.warnings)
        warnings += [n for n in caps.notes if n not in warnings]
        resolved = {**self.target.describe(), "warnings": warnings}
        return spec.model_copy(update={"resolved": resolved})

    def _check_cost_enforceable(self, study_id: str, spec: OptimizationSpec,
                                baseline_eval: Mapping[str, Any]) -> None:
        """A cost budget cannot be enforced against an application that reports no token usage;
        refuse to run a study whose *only* hard limit that is, instead of looping unbounded."""
        b = spec.budget
        if b.max_cost is None or baseline_eval["aggregate"].metrics.get("total_cost") is not None:
            return
        if b.max_trials is None and b.max_seconds is None:
            self.repo.set_study_status(study_id, "failed", stop_reason="cost_unmeasurable")
            raise ValueError(
                "max_cost cannot be enforced: the application reports no token usage, so its cost "
                "is undefined. Add max_trials or max_seconds as a hard limit.")
        log.warning("study %s: max_cost is not enforceable (application reports no token usage)",
                    study_id)

    def resume_study(self, study_id: str, budget: Budget | None = None,
                     on_trial: Callable[[dict[str, Any]], None] | None = None) -> OptimizationResult:
        study = self.repo.get_study(study_id)
        spec = OptimizationSpec.model_validate(study["spec"])
        if budget is not None:
            spec = spec.model_copy(update={"budget": budget})
        if study["dataset_key"] != self.dataset.content_hash:
            raise ValueError(f"study {study_id} ran on a different dataset version than the one "
                             "this service is bound to; refusing to mix datasets")
        old_hash = (spec.resolved or {}).get("application_hash")
        if self.target is not None and old_hash and old_hash != self.target.application_hash:
            raise ValueError(f"the application definition changed since study {study_id} "
                             "started; refusing to continue it against a different application")
        snap = self.repo.get_snapshot(study["baseline_config_id"])
        baselines = self.repo.list_evaluations(study_id=study_id, kind="baseline")
        if not baselines:
            raise ValueError(f"study {study_id} has no baseline evaluation to resume from")
        return self._search_and_finalize(study_id, spec, snap, baselines[0], on_trial)

    def _sync_with_repository(self, study_id: str, engine: OptimizationEngine,
                              snap: ConfigSnapshot) -> None:
        """Make engine and system of record agree after a restart.

        * Engine remembers trials the repository lacks (process died between the optimizer's
          ``tell`` and the DB write): backfill them (no per-case results exist for these).
        * Engine remembers nothing but the repository has trials (grid engine, no optimizer
          storage): rebuild the engine's state from the repository.
        """
        stored = self.repo.list_trials(study_id)
        if not stored and not engine.records:
            return
        if engine.resumed:
            numbers = {t["number"] for t in stored}
            for rec in engine.records:
                if rec.trial_id not in numbers:
                    cs = ConfigSnapshot.create(self.registry, rec.config,
                                               description=f"trial {rec.trial_id} (reconciled)",
                                               parent=snap)
                    self.repo.save_snapshot(cs)
                    self.repo.add_trial(study_id, rec, "train", cs.config_id, [])
                    log.warning("study %s: reconciled trial %s missing from the repository",
                                study_id, rec.trial_id)
            return
        records = [
            TrialRecord(
                trial_id=t["number"], config=t["config"], config_hash=t["config_hash"],
                metrics=t["metrics"], score=t["score"] if t["score"] is not None else 0.0,
                feasible=t["feasible"], violations=t["violations"], cost=t["cost"],
                cached=t["cached"], partial=t["state"] == "partial")
            for t in stored if t["state"] in ("complete", "partial")]
        failed = [(t["number"], hash_values(self.registry.normalize(t["config"])) if t["config"] else "",
                   t["cost"]) for t in stored if t["state"] == "failed"]
        engine.restore_history(records, failed=failed)

    # ------------------------------------------------------------ the loop
    def _search_and_finalize(self, study_id: str, spec: OptimizationSpec, snap: ConfigSnapshot,
                             baseline_eval: dict[str, Any],
                             on_trial: Callable[[dict[str, Any]], None] | None
                             ) -> OptimizationResult:
        self._cancel = False
        train, _val = self._optimization_cases()
        engine = create_engine(
            spec.algorithm, registry=self.registry, space=spec.search_space,
            base_config=dict(snap.values), objectives=spec.objectives, budget=spec.budget,
            seed=spec.seed, storage_url=self._storage_url(study_id), study_name=study_id)
        engine.initialize()
        self._sync_with_repository(study_id, engine, snap)
        self._engine = engine
        baseline_cost = float(baseline_eval["cost"])
        engine.tracker.charge(baseline_cost)  # baseline spend counts against the budget
        self.repo.set_study_status(study_id, "running")
        max_cost = spec.budget.max_cost
        log.info("study %s: %s search, budget=%s, estimated trials=%s", study_id,
                 spec.algorithm.value, spec.budget.model_dump(exclude_none=True),
                 engine.estimated_trials())

        exhausted = False
        while engine.should_stop() is None:
            sugg = engine.suggest_trial()
            if sugg is None:
                exhausted = True
                break
            trial_cfg_snap = ConfigSnapshot.create(
                self.registry, sugg.config, description=f"trial {sugg.trial_id}", parent=snap)
            self.repo.save_snapshot(trial_cfg_snap)
            if sugg.cached_metrics is not None:
                rec = engine.record_result(sugg.trial_id, sugg.cached_metrics, cost=0.0)
                self.repo.add_trial(study_id, rec, "train", trial_cfg_snap.config_id, [])
                event = {"number": rec.trial_id, "state": "complete", "cached": True,
                         "score": rec.score, "config": rec.config}
            else:
                limit = None if max_cost is None else max(0.0, max_cost - engine.tracker.spent_cost)
                try:
                    res = self._run(sugg.config, train, cost_limit=limit)
                except AdapterError as e:
                    engine.record_failure(sugg.trial_id, str(e))
                    self.repo.add_failed_trial(study_id, sugg.trial_id, str(e), sugg.config)
                    event = {"number": sugg.trial_id, "state": "failed", "error": str(e)}
                else:
                    if res.failed:
                        reason = res.failure_reason or "trial failed"
                        engine.record_failure(sugg.trial_id, reason, cost=res.cost)
                        self.repo.add_failed_trial(study_id, sugg.trial_id, reason, sugg.config)
                        event = {"number": sugg.trial_id, "state": "failed", "error": reason}
                    else:
                        rec = engine.record_result(sugg.trial_id, res.aggregate.metrics,
                                                   cost=res.cost)
                        self.repo.add_trial(study_id, rec, "train", trial_cfg_snap.config_id,
                                            res.case_evaluations)
                        event = {"number": rec.trial_id,
                                 "state": "partial" if rec.partial else "complete",
                                 "cached": False, "score": rec.score, "feasible": rec.feasible,
                                 "config": rec.config}
            log.info("study %s trial %s: %s", study_id, event["number"], event["state"])
            if on_trial is not None:
                on_trial(event)

        stop = engine.should_stop()
        if stop is None:
            stop = StopReason.SEARCH_SPACE_EXHAUSTED if exhausted else None
        stop_reason = stop.value if stop else "unknown"
        return self._finalize(study_id, spec, snap, baseline_eval, engine, stop_reason)

    # ------------------------------------------------------------ validation + holdout
    def _finalize(self, study_id: str, spec: OptimizationSpec, snap: ConfigSnapshot,
                  baseline_eval: dict[str, Any], engine: OptimizationEngine,
                  stop_reason: str) -> OptimizationResult:
        objectives = spec.objectives
        baseline_metrics = baseline_eval["aggregate"].metrics
        baseline_score = objectives.scalar_score(baseline_metrics)
        state = engine.get_optimization_state()
        total_cost = float(engine.tracker.spent_cost)
        best_train = engine.get_best_trials(1)
        base_summary: dict[str, Any] = {
            "n_trials": state["n_trials"], "n_failed": state["n_failed"],
            "n_cached": state["n_cached"], "total_search_cost": total_cost,
            "baseline_score": baseline_score, "stop_reason": stop_reason,
            "strategy": state["strategy"], "baseline_config": dict(snap.values),
            "baseline_evaluation_id": baseline_eval["id"],
        }

        if stop_reason == StopReason.CANCELLED.value:
            self.repo.set_study_status(study_id, "cancelled", stop_reason=stop_reason,
                                       summary={**base_summary, "selected_on": "none"})
            return OptimizationResult(
                study_id=study_id, status="cancelled", stop_reason=stop_reason,
                n_trials=state["n_trials"], baseline_score=baseline_score,
                best_score=best_train[0].score if best_train else None, improvement=None,
                baseline_config=dict(snap.values), winner_config=None, selected_on="none",
                total_search_cost=total_cost, simulated=self.simulated)

        shortlist = engine.get_best_trials(spec.top_n_for_validation)[:spec.top_n_for_validation]
        _, val_cases = self._optimization_cases()
        winner = None
        winner_val: ExperimentResult | None = None
        winner_score = float("-inf")
        for cand in shortlist:
            cs = ConfigSnapshot.create(self.registry, cand.config,
                                       description=f"validation candidate (trial {cand.trial_id})",
                                       parent=snap)
            self.repo.save_snapshot(cs)
            vres = self._run(cand.config, val_cases)
            self.repo.save_evaluation(
                kind="validation", partition="validation", study_id=study_id,
                config_id=cs.config_id, aggregate=vres.aggregate,
                case_evaluations=vres.case_evaluations, cost=vres.cost, simulated=vres.simulated)
            if vres.failed or not objectives.check_constraints(vres.aggregate.metrics).feasible:
                continue
            score = objectives.scalar_score(vres.aggregate.metrics)
            if score > winner_score:
                winner, winner_val, winner_score = (cand, cs), vres, score

        if winner is None or winner_val is None:
            summary = {**base_summary, "selected_on": "validation",
                       "note": "no candidate satisfied the constraints on the validation set"}
            self.repo.set_study_status(study_id, "completed", stop_reason=stop_reason,
                                       summary=summary)
            return OptimizationResult(
                study_id=study_id, status="completed", stop_reason=stop_reason,
                n_trials=state["n_trials"], baseline_score=baseline_score, best_score=None,
                improvement=None, baseline_config=dict(snap.values), winner_config=None,
                selected_on="validation", total_search_cost=total_cost, simulated=self.simulated)

        cand, win_snap = winner
        base_val = self._run(snap.values, val_cases)  # baseline on validation: fair comparison
        self.repo.save_evaluation(
            kind="baseline_validation", partition="validation", study_id=study_id,
            config_id=snap.config_id, aggregate=base_val.aggregate,
            case_evaluations=base_val.case_evaluations, cost=base_val.cost,
            simulated=base_val.simulated)
        validated_improvement = winner_score > objectives.scalar_score(base_val.aggregate.metrics)
        selection: dict[str, Any] = {
            **base_summary, "selected_on": "validation",
            "winner_config_id": win_snap.config_id, "winner_config": dict(win_snap.values),
            "winner_trial": cand.trial_id, "winner_train_score": cand.score,
            "winner_validation_score": winner_score,
            "validated_improvement": validated_improvement,
            "config_diff": config_diff(snap.values, win_snap.values),
        }

        prior_summary = self.repo.get_study(study_id).get("summary") or {}
        if self.repo.list_evaluations(study_id=study_id, kind="holdout"):
            # The holdout was already used by an earlier finalization of this study: it is a
            # single-use resource. Never evaluate on it again - that would let the extended
            # search leak into the final estimate.
            return self._finalize_without_holdout(
                study_id, snap, selection, prior_summary, cand.score, baseline_score, state,
                total_cost, stop_reason, win_snap.config_id, winner_score)

        # --- the one and only holdout access: after every search/selection query is done
        holdout_cases = list(self.partitioned.holdout(
            reason=f"final validation of study {study_id}: selected winner vs baseline (one-time)"))
        win_h = self._run(win_snap.values, holdout_cases)
        base_h = self._run(snap.values, holdout_cases)
        win_hid = self.repo.save_evaluation(
            kind="holdout", partition="holdout", study_id=study_id, config_id=win_snap.config_id,
            aggregate=win_h.aggregate, case_evaluations=win_h.case_evaluations, cost=win_h.cost,
            simulated=win_h.simulated)
        base_hid = self.repo.save_evaluation(
            kind="baseline_holdout", partition="holdout", study_id=study_id,
            config_id=snap.config_id, aggregate=base_h.aggregate,
            case_evaluations=base_h.case_evaluations, cost=base_h.cost, simulated=base_h.simulated)

        comparison = compare_runs(base_h.case_evaluations, win_h.case_evaluations, seed=spec.seed)
        regression_detection = None
        if spec.regression_config is not None:
            regression_detection = RegressionDetector(spec.regression_config).detect(
                base_h.case_evaluations, win_h.case_evaluations,
                groups={c.id: c.category for c in holdout_cases}, seed=spec.seed)
            regressions = regression_detection.to_report()
        else:
            regressions = detect_regressions(
                base_h.aggregate.metrics, win_h.aggregate.metrics, spec.regression_thresholds,
                n_samples=len(holdout_cases))
        holdout_improvement = (objectives.scalar_score(win_h.aggregate.metrics)
                               - objectives.scalar_score(base_h.aggregate.metrics))
        verdict = build_verdict(holdout_improvement, comparison, regressions)
        summary = {
            **selection,
            "holdout_evaluation_id": win_hid, "baseline_holdout_evaluation_id": base_hid,
            "holdout_improvement": holdout_improvement,
            "comparison": {k: v.model_dump() for k, v in comparison.items()},
            "regressions": regressions.model_dump(),
            "regression_detection": (regression_detection.model_dump(mode="json")
                                     if regression_detection else None),
            "verdict": verdict.model_dump(),
            "n_holdout_cases": len(holdout_cases),
        }
        self.repo.set_study_status(study_id, "completed", stop_reason=stop_reason, summary=summary)
        return OptimizationResult(
            study_id=study_id, status="completed", stop_reason=stop_reason,
            n_trials=state["n_trials"], baseline_score=baseline_score, best_score=cand.score,
            improvement=cand.score - baseline_score, baseline_config=dict(snap.values),
            winner_config=dict(win_snap.values), winner_config_id=win_snap.config_id,
            selected_on="validation", total_search_cost=total_cost,
            holdout_improvement=holdout_improvement, simulated=self.simulated)

    # ------------------------------------------------------------ prompt optimization seam
    def select_prompt(self, candidates: list[str], optimizer: str = "versioned_selector",
                      objectives: ObjectiveSet | None = None, top_n: int = 2,
                      base_config: Mapping[str, Any] | None = None) -> PromptOptimizationResult:
        """Pick a ``system_prompt_version`` with a prompt optimizer. Evaluations run on the train
        and validation partitions only - the optimizer's evaluate callable has no way to name the
        holdout, and this method never calls the audited holdout accessor."""
        from ragoptima.optimization.objectives import preset

        param = self.registry.get("system_prompt_version")
        for c in candidates:
            err = param.check_value(c)
            if err:
                raise ValueError(err)
        base = self.registry.normalize(base_config or self.registry.defaults())
        objs = objectives or preset("balanced")
        train, val = self._optimization_cases()
        snap_parent = self.baseline_snapshot(base)

        def evaluate(cand: PromptCandidate, partition: str) -> Mapping[str, float | None]:
            cfg = self.registry.normalize({**base, "system_prompt_version": cand.id})
            cs = ConfigSnapshot.create(self.registry, cfg,
                                       description=f"prompt candidate {cand.id}", parent=snap_parent)
            self.repo.save_snapshot(cs)
            res = self._run(cfg, train if partition == "train" else val)
            self.repo.save_evaluation(
                kind=f"prompt_{partition}", partition=partition, study_id=None,
                config_id=cs.config_id, aggregate=res.aggregate,
                case_evaluations=res.case_evaluations, cost=res.cost, simulated=res.simulated)
            if res.failed:
                raise AdapterError(res.failure_reason or "evaluation failed")
            return res.aggregate.metrics

        opt = get_prompt_optimizer(optimizer, **({"top_n": top_n} if optimizer == "versioned_selector"
                                                  else {}))
        return opt.optimize([PromptCandidate(id=c) for c in candidates],
                            evaluate, objs)

    def _finalize_without_holdout(
            self, study_id: str, snap: ConfigSnapshot, selection: dict[str, Any],
            prior: dict[str, Any], best_score: float, baseline_score: float,
            state: dict[str, Any], total_cost: float, stop_reason: str, winner_config_id: str,
            winner_score: float) -> OptimizationResult:
        carried = ("holdout_evaluation_id", "baseline_holdout_evaluation_id", "holdout_improvement",
                   "comparison", "regressions", "verdict", "n_holdout_cases")
        if prior.get("winner_config_id") == winner_config_id and prior.get("holdout_evaluation_id"):
            # same configuration as the one validated earlier: that single result still applies
            summary = {**selection, **{k: prior[k] for k in carried if k in prior},
                       "holdout_reused": True}
            holdout_improvement = prior.get("holdout_improvement")
        else:
            evals = self.repo.list_evaluations(study_id=study_id, kind="holdout")
            summary = {
                **selection, "holdout_consumed": True, "holdout_evaluation_id": None,
                "previous_holdout_evaluation_id": evals[0]["id"],
                "previous_winner_config_id": prior.get("winner_config_id"),
                "verdict": {"level": "holdout_consumed", "text": (
                    "The holdout set was already used to validate an earlier winner of this "
                    "study and is single-use, so this (different) winner has NOT been "
                    "holdout-validated. Run a new study on a fresh holdout before deploying.")},
            }
            holdout_improvement = None
        self.repo.set_study_status(study_id, "completed", stop_reason=stop_reason, summary=summary)
        return OptimizationResult(
            study_id=study_id, status="completed", stop_reason=stop_reason,
            n_trials=state["n_trials"], baseline_score=baseline_score, best_score=best_score,
            improvement=best_score - baseline_score, baseline_config=dict(snap.values),
            winner_config=dict(selection["winner_config"]), winner_config_id=winner_config_id,
            selected_on="validation", total_search_cost=total_cost,
            holdout_improvement=holdout_improvement, simulated=self.simulated)

    # ------------------------------------------------------------ read models
    def pareto_front(self, study_id: str) -> list[dict[str, Any]]:
        study = self.repo.get_study(study_id)
        objectives = ObjectiveSet.model_validate(study["spec"]["objectives"])
        seen: set[str] = set()
        feas: list[dict[str, Any]] = []
        for t in self.repo.list_trials(study_id, state="complete"):
            if t["feasible"] and t["config_hash"] not in seen:
                seen.add(t["config_hash"])
                feas.append(t)
        idx = pareto_front([objectives.vector(t["metrics"]) for t in feas], objectives.directions)
        return [feas[i] for i in idx]

    def report(self, study_id: str) -> dict[str, Any]:
        study = self.repo.get_study(study_id)
        summary = study.get("summary") or {}
        spec = study["spec"]
        evals = {e["kind"]: e for e in self.repo.list_evaluations(study_id=study_id)}
        notice = SIMULATION_NOTICE if study["simulated"] else "Measured on a live application."
        objectives = ObjectiveSet.model_validate(spec["objectives"])
        report: dict[str, Any] = {
            "study_id": study_id, "name": study["name"], "status": study["status"],
            "simulated": study["simulated"], "notice": notice,
            "algorithm": study["algorithm"], "budget": spec["budget"],
            "n_trials": summary.get("n_trials"), "stop_reason": study["stop_reason"],
            "total_search_cost": summary.get("total_search_cost"),
            "strategy": summary.get("strategy"),
            "strategy_explanation": (
                f"{objectives.explanation} Algorithm: {study['algorithm']} "
                f"({'Pareto/NSGA-II multi-objective, no scalarization' if summary.get('strategy') == 'pareto' else 'optimizes the weighted normalized scalar score'}). "
                "Final selection among the shortlist uses the scalar score on the validation set."),
            "objectives": objectives.model_dump(mode="json"),
            "baseline": evals["baseline"]["aggregate"].metrics if "baseline" in evals else None,
            "winner": None, "holdout": None, "comparison": summary.get("comparison"),
            "regressions": summary.get("regressions"), "config_diff": summary.get("config_diff"),
            "verdict": summary.get("verdict"),
            "validated_improvement": summary.get("validated_improvement"),
            "limitations": [
                "Optimizer-selected scores on train/validation are optimistically biased; only the "
                "holdout numbers are unbiased, and they come from a single evaluation.",
                f"Holdout evaluation used n={summary.get('n_holdout_cases', 0)} cases; bootstrap "
                "confidence intervals treat cases as independent and small differences are not "
                "claimed significant.",
                "Metrics are deterministic lexical heuristics (no LLM judge, no human labels).",
                "Only one holdout evaluation was made; re-using the holdout for further model "
                "selection would invalidate it.",
                "Trials ran sequentially; parallel/distributed execution is not implemented.",
            ] + (["All numbers are SIMULATED (synthetic corpus, simulated latency and cost); they "
                  "are not production measurements."] if study["simulated"] else []),
        }
        if summary.get("winner_config"):
            winner_val = [e for e in self.repo.list_evaluations(study_id=study_id, kind="validation")
                          if e["config_id"] == summary["winner_config_id"]]
            report["winner"] = {"config": summary["winner_config"],
                                "config_id": summary["winner_config_id"],
                                "trial": summary.get("winner_trial"),
                                "validation": winner_val[-1]["aggregate"].metrics
                                if winner_val else None}
            if summary.get("holdout_evaluation_id"):  # absent when the holdout was consumed earlier
                report["holdout"] = {
                    "baseline": evals["baseline_holdout"]["aggregate"].metrics,
                    "winner": evals["holdout"]["aggregate"].metrics,
                    "improvement_in_scalar_score": summary.get("holdout_improvement"),
                }
        return report

    # ------------------------------------------------------------ analytics (train data only)
    def analyze(self, study_id: str, kind: str, **kw: Any) -> dict[str, Any]:
        return self.analytics.run(study_id, kind, **kw)

    def analytics_report(self, study_id: str, **kw: Any) -> dict[str, Any]:
        return self.analytics.report(study_id, self.report, **kw)

    def compare_evaluations(self, baseline_evaluation_id: str, candidate_evaluation_id: str,
                            **kw: Any) -> dict[str, Any]:
        return self.analytics.compare(baseline_evaluation_id, candidate_evaluation_id, **kw)

    def export_configuration(self, study_id: str, fmt: str, approved_by: str) -> dict[str, Any]:
        study = self.repo.get_study(study_id)
        summary = study.get("summary") or {}
        if not (approved_by or "").strip():
            raise ExportRefused("explicit human approval (approved_by) is required for export")
        if not summary.get("holdout_evaluation_id") or not summary.get("winner_config_id"):
            raise ExportRefused("no holdout validation exists for this study; refusing to export "
                                "an unvalidated configuration")
        content = self.repo.export_snapshot(summary["winner_config_id"], fmt)
        self.repo.save_export(study_id, summary["winner_config_id"], fmt, approved_by,
                              summary["holdout_evaluation_id"], content)
        return {
            "study_id": study_id, "config_id": summary["winner_config_id"], "format": fmt,
            "content": content, "approved_by": approved_by,
            "holdout_evaluation_id": summary["holdout_evaluation_id"],
            "holdout_regressions": (summary.get("regressions") or {}).get("regressions", []),
            "simulated": study["simulated"], "notice": EXPORT_NOTICE,
        }
