# Optimization analytics (phases 6-7)

This document covers (1) the hardened optimizer interface, (2) the prompt-optimization seam, and
(3) the analytics layer: parameter importance, sensitivity, correlations, interactions, trade-off
explanations, grounded recommendations, experiment comparison and the configurable regression
detector. Everything here is deterministic for a given seed and uses numpy only (no scikit-learn,
no scipy).

> **Scope guarantee.** Analytics and recommendations are computed from **train-partition trials
> only**. They never read holdout data, never call the application adapter, and nothing they
> produce is fed back into any optimizer. All results are *associations within the sampled
> trials* - never causal claims. Demo data is simulated.

## 1. Optimizer interface semantics (phase 6)

`OptimizationEngine` (`optimization/engine.py`) keeps the contract
`initialize / suggest_trial / record_result / update_study / get_best_trials /
get_optimization_state / should_stop`. What changed is how the edges behave:

| Situation | Behaviour |
|---|---|
| `record_result`/`record_failure` for an unknown, already-recorded or failed trial | `TrialStateError` (never a silent no-op) |
| second `suggest_trial` while one is outstanding | `TrialStateError` (engine is sequential, `max_pending = 1`); `abandon_pending()` records outstanding suggestions as failures |
| negative / NaN / inf `cost` | `ValueError` *before* any state change - the trial stays pending, so the caller can retry |
| non-numeric metric value | `ValueError`; non-finite numbers are stored as `None`, never NaN/inf |
| objective metric missing or non-finite ("partial" result) | recorded (cost counted, persisted, `partial=True`), **infeasible**, never best/Pareto, never served from the duplicate cache, fed to Optuna as a `FAIL` (invisible to the sampler), counts as a failure toward the circuit breaker |
| duplicate configuration | served from cache with `cached_metrics` (cost 0, still counts toward `max_trials`); cached metrics always win over caller-supplied ones |
| invalid draw (violates registry constraints) | recorded as invalid in the Optuna study, re-drawn, never executed; count restored on resume |
| `suggest_trial` after any stop condition | returns `None` - nothing is handed out past a budget/stop |
| `Budget.max_consecutive_failures` (new, optional) | circuit breaker: stop reason `too_many_failures` |
| resume | restores trial counts, spend **including failed trials**, the most expensive trial (cost projection), patience/failure streaks (replayed in trial order) and elapsed time |
| resume with a different algorithm or objective set | `ResumeError` - stored scores would be inconsistent |
| crashed (asked, never told) trial | closed on resume, reported as `n_interrupted`, **not** counted toward the budget (its spend is unknown) |
| unreadable completed trial in storage | skipped with a warning (`n_unreadable`) but **counted** toward the budget |
| engines without native storage (grid) or a lost Optuna study | `restore_history()` rebuilds from the repository; trial ids continue after the highest id seen |
| process died between optimizer `tell` and DB write | service reconciles on resume (backfills the missing trial) |
| resuming a finalized study | the holdout is single-use: **no second holdout evaluation**. If the winner is unchanged the original holdout result is reused (`holdout_reused`); if it changed the study records `holdout_consumed`, the verdict level is `holdout_consumed`, and export is refused |

Known limits: execution is still sequential; a resumed engine without native storage starts its
sampler fresh (history is restored for budgets/dedup, not replayed into TPE); crash detection
assumes a single writer per study.

## 2. Prompt-optimization seam

`optimization/prompt_optimizer.py`:

* `PromptOptimizer` ABC (`availability()`, `optimize(candidates, evaluate, objectives)`).
* `VersionedPromptSelector` (built in): evaluates every candidate on **train**, shortlists the top
  *n* feasible ones, selects on **validation** (ties broken by candidate id). Failed, partial or
  constraint-violating candidates are excluded, not selected.
* `DSPyPromptOptimizer` (optional extra, `pip install 'ragoptima[dspy]'`): **seam only**.
  `availability()` reports `available: false` when `dspy` is not importable, and also when it is
  importable but no compile bridge was injected. `optimize` then raises
  `PromptOptimizerUnavailable` (HTTP 501). A bridge may be injected (`compile_fn`); ragoptima
  re-validates whatever it returns on the validation partition. **No DSPy integration was run in
  this milestone.**
* The `evaluate(candidate, partition)` callable is wrapped in a guard that raises
  `PartitionViolation` for any partition other than `train`/`validation`: the holdout is
  structurally unreachable.

`OptimizationService.select_prompt()` wires it to the real runner; REST: `GET /api/prompt-optimizers`,
`POST /api/prompt-optimizers/select`.

## 3. The trial table (the single guarded entry point)

`analytics/trial_table.py::build_trial_table` turns persisted trials into a table:

* raises `HoldoutLeakageError` if any row has `partition == "holdout"`;
* keeps complete trials only (failed/partial are counted in `n_excluded`);
* counts duplicate configurations (same `config_hash`, cached re-visits) once;
* marks conditional parameters (e.g. `bm25_weight` outside hybrid retrieval) as *inactive* in the
  rows where they do not apply - they are analysed only on rows where they are active, and the
  active sample size is reported.

## 4. Analyses

All analyses return pydantic reports with `warnings` and `caveats`, refuse to rank below 8 usable
trials (`insufficient_data`), and flag results below 30 usable trials (`min_samples`, configurable).

### Parameter importance (`/parameter-importance`)
Two independent estimates, side by side:
1. **Variance explained** (primary ranking): bias-corrected omega^2 of grouping trials by a
   parameter (categorical levels or quantile bins), bootstrap CI, seeded permutation p-value,
   Holm correction across parameters. Permutation p-values have a floor of `1/(n_perm+1)`.
2. **Random-forest permutation importance** on a numpy surrogate (out-of-bag), reported with the
   surrogate's OOB R^2; a poor surrogate (R^2 < 0.2) produces an explicit warning.

Confidence per parameter: `insufficient` (n_active < 8) / `low` (not significant after Holm, or
n < 30) / `medium` (significant, n >= 30) / `high` (additionally n >= 100 and the surrogate
corroborates). The report also warns about: adaptive sampling (TPE/NSGA-II concentrate samples, so
importance describes the explored region), fewer than 5 trials per varied parameter, infeasible
trials included, methods disagreeing.

### Sensitivity (`/sensitivity`)
Per parameter: profile (mean target, standard error, trial ids per level/bin), effect range,
normalized effect, trend (Holm-corrected Spearman + monotonicity of binned means: increasing /
decreasing / non_monotonic / flat). Plus **one-factor pairs** - trials whose normalized configs
differ in exactly one parameter, the closest thing to controlled comparisons in the data (often
absent with random/TPE sampling; the report says so) - and the one-factor neighbours of the best
feasible trial.

### Correlations (`/correlations`)
Spearman (Bonett-Wright Fisher-z CI, normal-approximation p) for numeric parameters, correlation
ratio eta (ANOVA F-test p) for categorical ones, Holm-corrected across all parameter x metric
tests (default metric scope: the study's objective metrics, so the correction is not drowned by
dozens of irrelevant metrics). Metric x metric trade-offs use the sign and each objective's
direction; unknown directions are not guessed. Strongly correlated numeric parameters
(|rho| >= 0.7) raise a "confounded sampling" warning.

### Interactions (`/interactions`)
Pairwise: extra variance explained by the full cell-means model over the best additive model,
minus its permutation-null mean, with a permutation p-value (Holm-corrected over pairs) and the
cell table (means + trial ids). Limitation (reported): only the 8 most marginally important
parameters are examined when more vary, so a *pure* interaction between parameters with no
marginal effect can be missed in large spaces.

### Trade-offs (`/tradeoffs`)
Pareto front over feasible, complete trials (whichever algorithm ran), identical outcome vectors
merged into one point, extremes per objective, the knee (closest to the ideal in normalized
objective space - encodes the study's objective bounds, i.e. a preference), marginal rates between
adjacent front points (two objectives only), and for each dominated trial a real dominator. States
"no trade-off" when one trial wins everything.

## 5. Recommendation engine (`/recommendations`)

`analytics/recommendations.py`; rule-based, deterministic (stable ids and ordering, seeded
bootstrap/permutation).

Kinds: `best_configuration`, `tradeoff`, `parameter_value`, `numeric_trend`, `numeric_region`,
`interaction`, `expand_range`, `failure_pattern`, `infeasibility_pattern`,
`no_detectable_effect`, `collect_more_data`.

Guarantees, each enforced in code and tested:

* **Grounded.** Every recommendation carries `supporting_trial_ids` (and `comparison_trial_ids`)
  with counts (`n_supporting`, capped lists + `truncated`). `validate_grounding` rejects
  recommendations without supporting trials or citing unknown trial ids.
* **No causal claims.** `check_non_causal` lints title/statement/action (causal verbs such as
  "improves", "causes", "because", "leads to", "will increase" are rejected at model
  construction); `causal_claim` is always `false`; actions are phrased as hypotheses to test in a
  follow-up study; every item has association caveats.
* **Train data only** (see section 3); the report states `data_scope` and `uses_holdout: false`.
* **Honest about small data.** < 12 usable trials: only `collect_more_data`. < `min_samples`:
  nothing above `low` confidence plus an explicit `collect_more_data`. `best_configuration` is
  never `high` (winner's curse) and says to validate it on validation and a fresh holdout.
* Adaptive-sampling disclosure on affected kinds; interacting parameters are never declared
  irrelevant; `expand_range` only says what was *not tested*, never what lies beyond the bound.

## 6. Experiment comparison (`/api/comparisons`)

`analytics/experiments.py::compare_experiments`: two stored evaluations on the **same partition**,
paired by `case_id`; paired bootstrap CI per per-case metric (seeded), two-sided bootstrap
p-value, Holm adjustment across metrics, paired effect size (d_z), a direction-aware outcome
(`better` / `worse` / `different` / `no_clear_difference` / `insufficient_data`, based on the
adjusted test), config diff, unpaired-case accounting, and the regression detector. Refuses
self-comparison, mixed partitions and zero overlap. Comparing *existing* holdout evaluations is a
descriptive read (no new holdout evaluation is run) and is labelled so. Caveats: cases are treated
as independent and optimizer selection bias is ignored.

## 7. Configurable regression detector

`analytics/regression.py`: `RegressionConfig(rules=[MetricRule(...)], min_samples, confidence,
fail_on, check_slices, slices_affect_verdict, min_group_size)`.

* `MetricRule`: metric, direction, `max_abs_change` and/or `max_rel_change` (tolerated worsening),
  `absolute_limit` (budget), severity (`critical`/`warning`). A rule without a tolerance or limit
  is rejected.
* Paired bootstrap per rule (percentile metrics such as `p95_latency_ms` are bootstrapped as
  percentiles). Status: `confirmed` (CI of the loss beyond tolerance), `suspected` (point estimate
  beyond tolerance, CI includes tolerable values), `within_tolerance`, `insufficient_data`.
  `fail_on` picks whether `suspected` fails a run.
* Optional per-slice (e.g. question category) checks; informational unless
  `slices_affect_verdict`.
* `RegressionConfig.from_thresholds(...)` mirrors the legacy `RegressionThresholds`;
  `RegressionDetection.to_report()` feeds the existing honest-verdict pipeline. Set
  `OptimizationSpec.regression_config` (or `regression_config` in `POST /api/optimization/start`)
  to use it for the holdout check; otherwise the legacy point-estimate detector runs unchanged.

## 8. REST endpoints and persistence

| Endpoint | Purpose |
|---|---|
| `GET /api/optimization/{id}/parameter-importance` `/sensitivity` `/correlations` `/interactions` `/tradeoffs` `/recommendations` | compute-or-serve-stored analysis (`?target=score|<metric>&min_samples=30&seed=0&refresh=false`) |
| `GET /api/optimization/{id}/analyses[?kind=]`, `GET /api/analyses/{analysis_id}` | list / fetch stored results |
| `POST /api/reports/{id}/analytics`, `GET /api/reports/{id}/analytics` | generate + persist / fetch the composed report (study report + all analyses; analytics sections are train-only, the embedded study report keeps its single holdout evaluation) |
| `POST /api/comparisons`, `GET /api/comparisons[?study_id=]`, `GET /api/comparisons/{id}` | paired comparison of two stored evaluations |
| `GET /api/prompt-optimizers`, `POST /api/prompt-optimizers/select` | prompt seam (501 `optimizer_unavailable` for DSPy without extra/bridge) |

Tables (append-only, ORM-guarded against UPDATE/DELETE): `analysis_results`
(study, kind, input fingerprint, params, payload; unique per study+kind+fingerprint) and
`comparisons`. Results are deterministic functions of (trial set, objectives, params, seed), so an
identical request is answered from storage (`cached: true`); `refresh=true` recomputes and gets
the same row back. `ragoptima analyze <study_id|latest> --kind all` prints the same results from the
CLI (`docs/analytics_output_sample.txt` is real output from a 30-trial TPE demo study).

## 9. How this is tested

* **Known synthetic landscapes** (`tests/landscapes.py`): response functions with known true
  drivers sampled over the real registry - importance must rank them in the known order and keep
  nuisance parameters indistinguishable from noise (Holm-corrected); a XOR landscape whose main
  effects are ~0 must be found by the interaction analysis and not by importance; an additive
  landscape must produce no significant interaction; one-factor pairs reproduce exact analytic
  deltas; Holm correction must keep 25 null metrics null while a real effect survives.
* **No holdout feedback**: `HoldoutLeakageError` on holdout rows; analytics execute zero adapter
  queries and leave the audited holdout counter unchanged; poisoning every holdout label leaves
  every analysis and recommendation byte-identical; prompt optimizers cannot name the holdout;
  resuming a finalized study never evaluates the holdout again.
* Engine edge cases, budget guarantees across restarts, crash reconciliation, persistence,
  REST and CLI.

## 10. Honest limitations

* Associations, not causes; adaptive samplers bias importance toward the explored region.
* Small studies (the 30-trial demo) rarely yield significant parameter-level findings - the
  engine says so instead of inventing patterns (see `docs/analytics_output_sample.txt`).
* Permutation p-values are Monte-Carlo with a resolution floor; Spearman p-values are normal
  approximations; ANOVA assumes roughly normal residuals; bootstrap CIs treat cases/trials as
  independent.
* Interactions: pairs only, capped at 8 parameters; the random-forest surrogate is small and
  depth-limited.
* DSPy is a seam only. The analytics tables exist in the PostgreSQL migration (`0003`, verified by
  the PostgreSQL migration tests), but the analytics endpoints themselves were only exercised on
  SQLite. Execution remains sequential. Analytics results are tenant-isolated through their study
  (see [SECURITY.md](SECURITY.md)).
* The Parameter Insights and Recommendations screens of the frontend do not call these endpoints
  yet ([FRONTEND.md](FRONTEND.md)); see also [API.md](API.md) and [OPTIMIZATION_GUIDE.md](OPTIMIZATION_GUIDE.md).
