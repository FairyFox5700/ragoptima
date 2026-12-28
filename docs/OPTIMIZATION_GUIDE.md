# Optimization guide

How RAGOptima searches for a better RAG configuration, how to bound it, and how to run it as a
background job. Everything below describes behaviour that exists and is tested in this
repository; the application being optimised in the demo is **simulated**.

## 1. The protocol (why you can trust the winner more than the best trial)

```mermaid
flowchart LR
    B[Baseline eval<br/>train] --> S[Search loop<br/>train only]
    S --> T[Top-N feasible trials]
    T --> V[Re-evaluate on<br/>validation]
    V --> W[Winner = best feasible<br/>on validation]
    W --> H[Holdout eval<br/>exactly once:<br/>winner + baseline]
    H --> C[Paired bootstrap · regression check · verdict]
    C --> E[Approved export<br/>nothing is applied]
    classDef holdout fill:#fff4e5,stroke:#d9822b,color:#333;
    class H holdout;
```

- The optimizer only ever sees the **train** partition. The runner receives a view of the dataset
  that has no holdout accessor.
- Train scores are optimistic (the optimizer chased them); the winner is chosen on
  **validation**, and only then is the **holdout** touched - once, audited, for the winner and
  the baseline.
- `top_n_for_validation` (1-10, default 3) controls the shortlist size.
- Export requires a holdout evaluation **and** an `approved_by` string, and still applies nothing.

## 2. Algorithms

| `algorithm` | What it does | Use it when | Caveats |
|---|---|---|---|
| `random` | Uniform random sampling (seeded) | baseline for comparisons; tiny budgets | no learning |
| `grid` | Deterministic enumeration of `grid_points` values per parameter, shuffled by `seed` | ≤ a few hundred combinations | refuses grids above `max_grid_size` (default 500); **keeps no state - cannot be paused or resumed** |
| `tpe` | Optuna TPE (Bayesian), 8 random start-up trials, single scalar objective | default; 20-200 trials | scalarised: weights matter |
| `nsga2` | Optuna NSGA-II, population 16, true multi-objective | you need the Pareto front, not one winner | needs ≥ 2 objectives (send `"mode": null` + `objectives`); no scalarisation; final winner still picked by scalar score on validation |

Duplicate configurations are served from a cache (cost 0) but still count toward `max_trials`;
50 consecutive duplicates end the study with `search_space_exhausted`. Parameters that are
inactive for the current configuration (e.g. `bm25_weight` unless `hybrid`) are normalised to
defaults so equivalent configurations hash identically.

## 3. Budgets - loops are always bounded

`Budget` refuses to exist without at least one hard limit:

| Field | Type | Behaviour |
|---|---|---|
| `max_trials` | int | hard cap (jobs: ≤ 5000; sync API: ≤ 200) |
| `max_seconds` | float | wall time, **cumulative across pause/resume/retry** (restored from the Optuna study) |
| `max_cost` | float | projected with the most expensive trial so far, so the cap is not exceeded after the first trial; the runner also aborts a single trial mid-way; baseline spend counts |
| `patience` | int | stop after N trials without improvement (`min_delta`) |
| `target_score` | float | stop when reached |
| cancel | - | `cancelled` stop reason (job cancel/pause use the same path) |

## 4. Objectives and constraints

Three presets (`quality_first`, `cost_efficiency`, `balanced`) or a custom `ObjectiveSet`:
each objective has a metric, direction, `lower`/`upper` scaling bounds and a weight; the scalar
score is the weighted mean of min-max-normalised values (missing metric = worst). Constraints
(`metric op threshold`) make a trial *infeasible*: it still teaches the sampler (Optuna
constraints) but is never returned as best or winner. `cost_efficiency` carries
`answer_correctness >= 0.6`. The preset ranges are illustrative defaults - override them per
project (e.g. your real latency SLO).

```json
{"objectives": {"objectives": [
   {"metric": "answer_correctness", "direction": "maximize", "lower": 0, "upper": 1, "weight": 3},
   {"metric": "p95_latency_ms", "direction": "minimize", "lower": 500, "upper": 4000, "weight": 1}],
  "constraints": [{"metric": "hallucination_rate", "op": "<=", "threshold": 0.1}]},
 "algorithm": "tpe", "mode": null, "max_trials": 60}
```

## 5. Search spaces

`SearchSpace.parameters` maps registry ids to `null` (use the registry range) or a `ParamRange`
(`minimum`/`maximum` or explicit `choices`). Validation happens **before any spend**:
unknown parameters, ranges outside the registry, parameters the adapter declares unsupported,
and cross-parameter constraint violations are rejected (`400 invalid_request`). Changing a
re-index parameter (`chunk_size`, `chunk_overlap`, `chunking_strategy`, `embedding_model`) is
expensive on a real application - the registry flags them (`requires_reindex`).

## 6. Running studies

| Mode | How | Use |
|---|---|---|
| CLI | `ragoptima demo --algorithm tpe --trials 30` | one-shot, prints baseline vs winner vs holdout |
| Synchronous API | `POST /api/optimization/start` | ≤ 200 trials, blocks the request |
| **Background job** | `POST /api/jobs/optimization` (+ `Idempotency-Key`) | production: any size, pause/resume/cancel, retries, recovery |

### Pause, resume, cancel - exact semantics

- Control is **cooperative at trial boundaries**: the worker checks the requested action after
  every trial, so a trial in flight always finishes (a very slow trial delays the pause).
- **Checkpoint** = every finished trial is persisted twice before the next starts - the
  application database (`trials`, `trial_cases`) and the Optuna storage (local SQLite file, or
  the dedicated PostgreSQL database in production). Resume (`OptimizationService.resume_study`)
  rebuilds the optimizer from Optuna, restores trial count, spent cost, elapsed time and best
  score, and continues; it never re-runs a completed trial.
- A trial that was *asked but not finished* when a worker died is discarded and re-drawn (its
  number is skipped, so trial numbers can be non-contiguous after a crash; none is duplicated).
- A crash *between* "told to Optuna" and "written to the application DB" can leave one trial in
  Optuna but not in the `trials` table. The study still finishes correctly; that single row is
  missing from the listing. (Tested crash points are before/after trials; this window is
  narrow and documented rather than hidden.)
- Pause leaves the study `paused` without touching the holdout; resume re-enters the same loop,
  then validation and the single holdout evaluation happen at the end as usual.
- **Holdout safety under failure**: if a worker dies after the holdout was evaluated but before
  the study was marked complete, recovery refuses to evaluate it again and fails the job with an
  explanation.
- Concurrency is **across jobs**, not within a study: trials of one study run sequentially
  (parallel trials with Optuna `constant_liar` are not implemented). `RAGOPTIMA_MAX_CONCURRENT_JOBS`
  bounds how many studies run at once.

## 7. Practical guidance

- Start with `random` as a control: if TPE cannot beat it at your budget, the landscape is flat
  or the evaluation noisy - say so rather than tuning harder.
- 30 trials is a demo budget; the TPE start-up phase alone is 8. Plan ≥ 50-100 for a real space.
- Keep `max_cost` and `max_seconds` set even when `max_trials` is: they are the guard rails
  against an expensive configuration.
- Read the `verdict` (`confirmed | directional | improved_with_regressions | not_confirmed`)
  before the numbers. `confirmed` needs a holdout improvement, no regression threshold fired
  and a paired-bootstrap CI that excludes zero on a primary metric.
- Re-using the holdout for further tuning invalidates it. If you iterate, refresh the dataset.

## 8. Known limits

- Evaluation metrics are lexical heuristics unless the optional RAGAS judge is used
  ([EVALUATION_GUIDE.md](EVALUATION_GUIDE.md)).
- Two spec-expected landscape effects (small chunks → higher context precision; hybrid > dense on
  recall) do **not** reproduce in the simulation (documented in ARCHITECTURE.md section 4).
- Parameter-importance analysis, sensitivity plots and the recommendation engine are not part of
  this branch.

## Optimizing a registered application

By default a study targets the built-in simulated application and dataset. To optimize your own
application, add explicit ids (all optional, all must belong to your tenant; omit them all for the
demo):

| field | meaning |
|---|---|
| `application_id` | a registered application (`POST /api/applications`); default `demo` |
| `dataset_id`, `dataset_version` | an imported dataset and an immutable version (default: its current version); default `demo` |
| `search_space_id`, `search_space_version` | a saved search space and version, instead of an inline `search_space` (giving both is a 400) |

Both `POST /api/optimization/start` and `POST /api/jobs/optimization` accept them. A job pins the
dataset and search-space *versions* when it is submitted, so later edits do not change a queued
job; the worker resolves the ids again for the job's own tenant.

What happens, in order, before the first trial is paid for:

1. ids are resolved in your tenant (anything else -> `404`);
2. the application is built through the secure connector adapter (egress policy, credentials from
   `env:` / `conn:` secret references), connected, its capabilities *discovered* and its health
   checked (`502 application_unreachable` if it cannot answer);
3. the search space is validated against what the application really supports: a parameter it
   does not map, one that needs an infrastructure change, or one that is unknown is refused with
   the reason (`400`) - nothing is "tried" and silently ignored. Re-index parameters are allowed
   but the study records the caveat (RAGOptima sends them; the application must re-index itself);
4. the baseline configuration must be accepted by the adapter; the dataset version needs cases in
   `train`, `validation` and `holdout`; a saved search space linked to another application is
   refused (`422`);
5. the baseline is evaluated on train. If the application cannot answer it, the study fails
   before any trial (`502`, status `failed`). If it reports no token usage its cost is undefined,
   so a budget whose only hard limit is `max_cost` is refused - add `max_trials` or `max_seconds`.

Then the usual protocol runs unchanged: the optimizer is fed by **train** only, the shortlist is
re-evaluated on **validation** and the winner is picked there, and the **holdout** is evaluated
exactly once (winner and baseline). The study spec stores `resolved`: the application and its
definition hash, dataset id/version/hash, search-space id/version/hash, the registry the
application owns, its capabilities and the warnings - so the study is reproducible and analytics
use the application's own parameter set. Measurements are labelled live (`simulated: false`)
unless the application itself is simulated.

## See also

- Post-run analysis (parameter importance, sensitivity, trade-offs, recommendations, prompt-optimizer seam): [ANALYTICS.md](ANALYTICS.md). Analytics read train-partition trials only and never feed back into the optimizer.
- Saved search spaces (`/api/search-spaces`) can be the target of a study: pass `search_space_id` (and optionally `search_space_version`) instead of an inline `search_space` ([API.md](API.md)).
- Screens for starting and watching studies: [FRONTEND.md](FRONTEND.md).
