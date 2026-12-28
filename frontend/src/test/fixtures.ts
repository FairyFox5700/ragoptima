/**
 * Payloads recorded from a real `ragoptima serve` (backend 0.1.0, simulated demo, world_seed=7)
 * and stored under e2e/fixtures. They double as the contract test corpus and as the mocked backend
 * for isolated frontend tests.
 */
import baselineRun from "../../e2e/fixtures/baseline-run.json";
import best from "../../e2e/fixtures/best-trials.json";
import capabilities from "../../e2e/fixtures/capabilities.json";
import comparison from "../../e2e/fixtures/comparison.json";
import datasetStats from "../../e2e/fixtures/dataset-stats.json";
import evaluations from "../../e2e/fixtures/evaluations.json";
import exportResult from "../../e2e/fixtures/export.json";
import health from "../../e2e/fixtures/health.json";
import parameters from "../../e2e/fixtures/parameters.json";
import pareto from "../../e2e/fixtures/pareto.json";
import paretoNsga2 from "../../e2e/fixtures/pareto-nsga2.json";
import report from "../../e2e/fixtures/report.json";
import reportNsga2 from "../../e2e/fixtures/report-nsga2.json";
import start from "../../e2e/fixtures/start.json";
import study from "../../e2e/fixtures/study.json";
import studyNsga2 from "../../e2e/fixtures/study-nsga2.json";
import trials from "../../e2e/fixtures/trials.json";
import trialsNsga2 from "../../e2e/fixtures/trials-nsga2.json";
import validateBad from "../../e2e/fixtures/validate-bad.json";
import validateOk from "../../e2e/fixtures/validate-ok.json";

export const fx = {
  baselineRun, best, capabilities, comparison, datasetStats, evaluations, exportResult, health, parameters,
  pareto, paretoNsga2, report, reportNsga2, start, study, studyNsga2, trials, trialsNsga2, validateBad, validateOk,
};
