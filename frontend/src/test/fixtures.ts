/**
 * Payloads recorded from a real backend and stored under e2e/fixtures. They double as the contract test
 * corpus and as the mocked backend for isolated frontend tests (see e2e/fixtures/README.md for provenance).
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
// --- catalog / platform / analytics (merged backend)
import anImportance from "../../e2e/fixtures/an-importance.json";
import anImportanceInsufficient from "../../e2e/fixtures/an-importance-insufficient.json";
import anRecommendations from "../../e2e/fixtures/an-recommendations.json";
import anRecommendationsInsufficient from "../../e2e/fixtures/an-recommendations-insufficient.json";
import anReport from "../../e2e/fixtures/an-report.json";
import anSensitivity from "../../e2e/fixtures/an-sensitivity.json";
import applicationCapabilities from "../../e2e/fixtures/application-capabilities.json";
import applicationCapabilitiesLive from "../../e2e/fixtures/application-capabilities-live.json";
import applicationCreated from "../../e2e/fixtures/application-created.json";
import applicationDemoCapabilities from "../../e2e/fixtures/application-demo-capabilities.json";
import applicationDemoTestConnection from "../../e2e/fixtures/application-demo-test-connection.json";
import applicationPreviewRequest from "../../e2e/fixtures/application-preview-request.json";
import applicationTestConnection from "../../e2e/fixtures/application-test-connection.json";
import applicationsList from "../../e2e/fixtures/applications-list.json";
import comparisonCreated from "../../e2e/fixtures/comparison-created.json";
import comparisonsList from "../../e2e/fixtures/comparisons-list.json";
import configurationCreated from "../../e2e/fixtures/configuration-created.json";
import configurationDerived from "../../e2e/fixtures/configuration-derived.json";
import configurationDiff from "../../e2e/fixtures/configuration-diff.json";
import configurationHistory from "../../e2e/fixtures/configuration-history.json";
import configurationsList from "../../e2e/fixtures/configurations-list.json";
import connectorTypes from "../../e2e/fixtures/connector-types.json";
import connectorValidateOk from "../../e2e/fixtures/connector-validate-ok.json";
import constraints from "../../e2e/fixtures/constraints.json";
import datasetCases from "../../e2e/fixtures/dataset-cases.json";
import datasetDemoStatistics from "../../e2e/fixtures/dataset-demo-statistics.json";
import datasetGet from "../../e2e/fixtures/dataset-get.json";
import datasetImport from "../../e2e/fixtures/dataset-import.json";
import datasetQuality from "../../e2e/fixtures/dataset-quality.json";
import datasetStatistics from "../../e2e/fixtures/dataset-statistics.json";
import datasetVersions from "../../e2e/fixtures/dataset-versions.json";
import datasetsList from "../../e2e/fixtures/datasets-list.json";
import evaluationsStudy from "../../e2e/fixtures/evaluations-study.json";
import jobCancelled from "../../e2e/fixtures/job-cancelled.json";
import jobPaused from "../../e2e/fixtures/job-paused.json";
import jobPausing from "../../e2e/fixtures/job-pausing.json";
import jobQueued from "../../e2e/fixtures/job-queued.json";
import jobSucceeded from "../../e2e/fixtures/job-succeeded.json";
import jobsList from "../../e2e/fixtures/jobs-list.json";
import parameterCreated from "../../e2e/fixtures/parameter-created.json";
import parametersCustom from "../../e2e/fixtures/parameters-custom.json";
import searchSpaceCreated from "../../e2e/fixtures/search-space-created.json";
import searchSpaceValidate from "../../e2e/fixtures/search-space-validate.json";
import searchSpaceValidateBad from "../../e2e/fixtures/search-space-validate-bad.json";
import searchSpaceVersions from "../../e2e/fixtures/search-space-versions.json";
import searchSpacesList from "../../e2e/fixtures/search-spaces-list.json";
import studiesList from "../../e2e/fixtures/studies-list.json";
import validateApp from "../../e2e/fixtures/validate-app.json";
import targetApplicationCapabilities from "../../e2e/fixtures/target-application-capabilities.json";
import targetApplications from "../../e2e/fixtures/target-applications.json";
import targetDatasetVersions from "../../e2e/fixtures/target-dataset-versions.json";
import targetDatasets from "../../e2e/fixtures/target-datasets.json";
import targetErrBoth from "../../e2e/fixtures/target-err-both-inline-and-id.json";
import targetErrSpaceMismatch from "../../e2e/fixtures/target-err-space-mismatch.json";
import targetErrUnknownDataset from "../../e2e/fixtures/target-err-unknown-dataset.json";
import targetErrUnknownDatasetVersion from "../../e2e/fixtures/target-err-unknown-dataset-version.json";
import targetErrVersionNeedsId from "../../e2e/fixtures/target-err-version-needs-id.json";
import targetJobSucceeded from "../../e2e/fixtures/target-job-succeeded.json";
import targetSearchSpaceVersions from "../../e2e/fixtures/target-search-space-versions.json";
import targetSearchSpaces from "../../e2e/fixtures/target-search-spaces.json";
import targetStart from "../../e2e/fixtures/target-start.json";
import targetStudiesList from "../../e2e/fixtures/target-studies-list.json";

export const fx = {
  baselineRun, best, capabilities, comparison, datasetStats, evaluations, exportResult, health, parameters,
  pareto, paretoNsga2, report, reportNsga2, start, study, studyNsga2, trials, trialsNsga2, validateBad, validateOk,
  anImportance, anImportanceInsufficient, anRecommendations, anRecommendationsInsufficient, anReport, anSensitivity,
  applicationCapabilities, applicationCapabilitiesLive, applicationCreated, applicationDemoCapabilities,
  applicationDemoTestConnection, applicationPreviewRequest, applicationTestConnection, applicationsList,
  comparisonCreated, comparisonsList, configurationCreated, configurationDerived, configurationDiff,
  configurationHistory, configurationsList, connectorTypes, connectorValidateOk, constraints, datasetCases,
  datasetDemoStatistics, datasetGet, datasetImport, datasetQuality, datasetStatistics, datasetVersions, datasetsList,
  evaluationsStudy, jobCancelled, jobPaused, jobPausing, jobQueued, jobSucceeded, jobsList, parameterCreated,
  parametersCustom, searchSpaceCreated, searchSpaceValidate, searchSpaceValidateBad, searchSpaceVersions,
  searchSpacesList, studiesList, validateApp,
  targetApplicationCapabilities, targetApplications, targetDatasetVersions, targetDatasets, targetErrBoth,
  targetErrSpaceMismatch, targetErrUnknownDataset, targetErrUnknownDatasetVersion, targetErrVersionNeedsId,
  targetJobSucceeded, targetSearchSpaceVersions, targetSearchSpaces, targetStart, targetStudiesList,
};
