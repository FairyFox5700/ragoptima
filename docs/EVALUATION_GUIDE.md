# Evaluation guide

What is measured, how, and how much to trust it. Metric definitions live in code
(`ragoptima.evaluation.evaluators.METRIC_CATALOG`: definition, formula, inputs, aggregation,
limitations) - this page explains the surrounding method. **All demo numbers are simulated.**

## 1. Evaluation data

- A `TestCase` carries a question and optional labels: `expected_answer`,
  `expected_document_ids`, `reference_contexts`, `metadata.answerable`, category.
- A `DatasetVersion` is immutable and content-hashed; partitions **train / validation /
  holdout** may not overlap and a normalised question may not straddle partitions
  (`LeakageError` at creation).
- The optimizer sees train only; the winner is picked on validation; holdout is read once
  through an audited accessor (see [OPTIMIZATION_GUIDE.md](OPTIMIZATION_GUIDE.md)).
- Metrics requiring a label that a case lacks return `None` and are *excluded*, never invented;
  aggregates report `sample_sizes` per metric so you can see how many cases each mean rests on.

The shipped demo dataset: 145 deterministic cases (87 train / 21 validation / 37 holdout)
over 30 synthetic legal contracts.

## 2. Metrics

| Group | Metrics | Needs labels |
|---|---|---|
| Retrieval | `recall@k`, `precision@k`, `mrr`, `ndcg@k`, `hit_rate@k` | `expected_document_ids` |
| Context | `context_precision`, `context_recall` | `reference_contexts` (verbatim) |
| Answer | `answer_correctness`, `answer_relevance` | `expected_answer`, `answerable` |
| Grounding | `faithfulness`, `hallucination_rate`, `citation_accuracy`, `abstention_accuracy` | answer + retrieved text (+ `answerable`) |
| Operational | `latency_ms` (mean, P50, P95, P99), `cost` (per query, per successful answer), `error_rate` | - |

Kinds are tagged **measured** (from the run), **reference** (against labels), **estimated**
(cost from a configurable `PricingTable`, whose default is an explicitly illustrative table), or
**llm_judge** (optional RAGAS).

### What the deterministic evaluators actually do

- *Answer correctness/relevance*: sentence-level lexical overlap with the expected answer; for
  unanswerable questions 1 = abstained, 0 = answered.
- *Hallucination*: claim-level - each answer sentence must be lexically contained in the
  retrieved chunks; a fabricated citation or an answer to an unanswerable question also flags
  the answer. It returns evidence ids and a confidence. It is a **heuristic**: paraphrases
  count as unsupported, near-verbatim copying as supported.
- *Cost*: tokens × `PricingTable`; a failed *trial* still charges its cost to the study budget.

## 3. Reading results honestly

- Train and validation scores of the selected configuration are optimistically biased;
  **holdout numbers are the only unbiased ones**, and they come from a single evaluation.
- Comparisons use a **paired bootstrap** (per-case deltas, 95% CI). A delta whose interval
  includes 0 is reported as *not significant*. Cases are treated as independent, which they may
  not be (several questions per contract) - intervals can be too narrow.
- `RegressionThresholds` flag drops that a scalar score can hide: quality drop > 0.02,
  hallucination rise > 0.02, latency/cost increase > 25%, optional absolute P95 budget; fewer
  than 30 samples → "insufficient data".
- Verdict levels: `confirmed`, `directional`, `improved_with_regressions`, `not_confirmed`.
  `confirmed` requires holdout improvement **and** no regression **and** a significant primary
  metric. The CLI's last line prints it; `GET /api/reports/{id}` includes the limitations list.

## 4. Optional LLM judge (RAGAS)

`pip install ragoptima[ragas]`, then use `RagasEvaluator` (see
`src/ragoptima/evaluation/ragas_evaluator.py`). It adds `ragas_faithfulness`,
`ragas_answer_relevancy`, `ragas_context_precision`, labelled `llm_judge`. It is **not** wired
into the demo, API or search loop: it needs a real model (Ollama by default), is not perfectly
reproducible, and is slow/costly - use it on a few finalists' validation/holdout runs.

## 5. Evaluator reliability - what exists and what does not

| Exists | Not built |
|---|---|
| Known-answer unit tests for every metric (`test_metrics.py`, `test_evaluation.py`) | LLM-judge calibration datasets, judge-prompt versioning |
| Holdout leakage tests, poisoned-holdout test (`test_service.py`) | Human review workflow, evaluator-disagreement reports |
| Honest verdict logic with tests (`test_verdict.py`) | Semantic-similarity metric, confidence calibration |
| Missing labels → `None`, never zero | Inter-annotator agreement tooling |

Until judge calibration exists, treat any LLM-judge score as a *signal to inspect*, not a ground
truth, and keep the deterministic metrics next to it.

## 6. Adding an evaluator

Implement `Evaluator` (id, name, description, `supported_inputs`, `metric_kinds`,
`evaluate(ctx) -> EvaluatorOutput`), register it in an `EvaluatorRegistry`, and add a `METRIC_CATALOG`
entry with its limitations. Return `None` for a metric you cannot compute; never fabricate a
value. Test it with a known-good and a known-bad example.

## See also

- Evaluator and metric catalog endpoints (`/api/evaluators`, `/api/metrics`, `/api/baselines`): [API.md](API.md).
- Datasets, partitions and leakage checks: [DATASETS.md](DATASETS.md). Registered applications and baselines: [CONNECTORS.md](CONNECTORS.md).
- Comparisons, regression detector and recommendations built on these metrics: [ANALYTICS.md](ANALYTICS.md).
