import "@/test/next-mocks";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { fx } from "@/test/fixtures";
import { httpError, missingRoute, mockClient, renderApp } from "@/test/render";
import { push, replace, searchParams } from "@/test/next-mocks";
import { ApplicationsScreen } from "./applications";
import { BuilderScreen } from "./builder";
import { CompareScreen } from "./compare";
import { ConfigurationScreen } from "./configuration";
import { DatasetsScreen } from "./datasets";
import { InsightsScreen } from "./insights";
import { LiveScreen } from "./live";
import { OverviewScreen } from "./overview";
import { RecommendationsScreen } from "./recommendations";
import { ReportsScreen } from "./reports";

const STUDY = fx.study.id;
const APP = fx.applicationsList.items.find((a) => !a.builtin)!;

beforeEach(() => {
  push.mockClear();
  replace.mockClear();
  searchParams.current = new URLSearchParams({ study: STUDY });
});

const reject = (e: ApiError) =>
  vi.fn(async () => {
    throw e;
  });

async function paste(el: HTMLElement, text: string) {
  await userEvent.clear(el);
  await userEvent.click(el);
  await userEvent.paste(text);
}

describe("Applications (wired)", () => {
  it("tests the connection of the selected application", async () => {
    const c = renderApp(<ApplicationsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /test connection/i }));
    await waitFor(() => expect(c.client.testConnection).toHaveBeenCalledWith(APP.id, null));
    expect(await screen.findByText("All steps passed")).toBeVisible();
  });

  it("validates and registers an application definition", async () => {
    const c = renderApp(<ApplicationsScreen />);
    const form = await screen.findByRole("form", { name: "Register application" });
    await userEvent.type(within(form).getByLabelText("Name"), "new-rag");
    await userEvent.click(within(form).getByRole("button", { name: "Validate definition" }));
    await waitFor(() => expect(c.client.validateConnector).toHaveBeenCalledOnce());
    await userEvent.click(within(form).getByRole("button", { name: "Register application" }));
    await waitFor(() => expect(c.client.createApplication).toHaveBeenCalledOnce());
    expect(vi.mocked(c.client.createApplication).mock.calls[0]![0]).toMatchObject({ name: "new-rag" });
  });

  it("rejects an unparsable definition without calling the backend", async () => {
    const c = renderApp(<ApplicationsScreen />);
    const form = await screen.findByRole("form", { name: "Register application" });
    await userEvent.type(within(form).getByLabelText("Name"), "x");
    await paste(within(form).getByLabelText("Definition (JSON)"), "{not json");
    await userEvent.click(within(form).getByRole("button", { name: "Register application" }));
    expect(await within(form).findByText(/not valid JSON/i)).toBeVisible();
    expect(c.client.createApplication).not.toHaveBeenCalled();
  });

  it("deletes an application only after confirmation", async () => {
    const c = renderApp(<ApplicationsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /delete application/i }));
    expect(c.client.deleteApplication).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /confirm delete/i }));
    await waitFor(() => expect(c.client.deleteApplication).toHaveBeenCalledWith(APP.id));
  });

  it("falls back honestly when the backend has no /api/applications", async () => {
    renderApp(<ApplicationsScreen />, mockClient({ applications: reject(missingRoute()) }));
    expect(await screen.findByText("Healthy")).toBeVisible();
    expect(await screen.findByRole("button", { name: /register an application/i })).toHaveAttribute("aria-disabled", "true");
  });
});

describe("Dataset Studio (wired)", () => {
  it("creates a dataset from pasted cases", async () => {
    const c = renderApp(<DatasetsScreen />);
    const form = await screen.findByRole("form", { name: "Create dataset" });
    await userEvent.type(within(form).getByLabelText("Name"), "mine");
    await userEvent.selectOptions(within(form).getByLabelText("Format"), "cases");
    await paste(within(form).getByLabelText("Content"), JSON.stringify([{ question: "Q1?", ground_truth: "A1" }]));
    await userEvent.click(within(form).getByRole("button", { name: "Create dataset" }));
    await waitFor(() => expect(c.client.createDataset).toHaveBeenCalledOnce());
    expect(vi.mocked(c.client.createDataset).mock.calls[0]![0]).toMatchObject({ name: "mine", cases: [{ question: "Q1?" }] });
  });

  it("imports CSV and reports row problems from the backend", async () => {
    const importDataset = reject(
      new ApiError({ kind: "http", status: 422, code: "invalid_dataset", message: "2 rows invalid", problems: ["row 3, ground_truth: required"] }),
    );
    renderApp(<DatasetsScreen />, mockClient({ importDataset }));
    const form = await screen.findByRole("form", { name: "Create dataset" });
    await userEvent.type(within(form).getByLabelText("Name"), "bad");
    await paste(within(form).getByLabelText("Content"), "question,ground_truth\nQ?,");
    await userEvent.click(within(form).getByRole("button", { name: "Create dataset" }));
    expect(await within(form).findByText(/row 3, ground_truth: required/)).toBeVisible();
    expect(importDataset).toHaveBeenCalledOnce();
  });

  it("validates before sending", async () => {
    const c = renderApp(<DatasetsScreen />);
    const form = await screen.findByRole("form", { name: "Create dataset" });
    await userEvent.click(within(form).getByRole("button", { name: "Create dataset" }));
    expect(await within(form).findByText("Name is required.")).toBeVisible();
    expect(c.client.importDataset).not.toHaveBeenCalled();
  });
});

describe("Configuration Studio (wired)", () => {
  it("validates against the backend and saves a configuration", async () => {
    const c = renderApp(<ConfigurationScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Validate with backend" }));
    await waitFor(() => expect(c.client.validateConfig).toHaveBeenCalledOnce());
    const form = await screen.findByRole("form", { name: "Save configuration" });
    await userEvent.type(within(form).getByLabelText("Name"), "baseline-v2");
    await userEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    await waitFor(() => expect(c.client.createConfiguration).toHaveBeenCalledOnce());
    expect(vi.mocked(c.client.createConfiguration).mock.calls[0]![0]).toMatchObject({ name: "baseline-v2" });
  });

  it("requires a name to save", async () => {
    const c = renderApp(<ConfigurationScreen />);
    const form = await screen.findByRole("form", { name: "Save configuration" });
    await userEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    expect(await within(form).findByText("Name is required.")).toBeVisible();
    expect(c.client.createConfiguration).not.toHaveBeenCalled();
  });

  it("selects a saved configuration and shows history and a diff", async () => {
    const c = renderApp(<ConfigurationScreen />);
    const table = await screen.findByRole("region", { name: "Saved configurations" });
    const first = fx.configurationsList.items[0]!;
    await userEvent.click(within(table).getByRole("button", { name: `Select ${first.name ?? first.config_id}` }));
    expect(await screen.findByTestId("config-detail")).toBeVisible();
    await waitFor(() => expect(c.client.configurationHistory).toHaveBeenCalledWith(first.config_id, expect.anything()));
    const other = fx.configurationsList.items[1];
    if (other) {
      await userEvent.selectOptions(screen.getByLabelText("Compare with"), other.config_id);
      await waitFor(() => expect(c.client.configurationDiff).toHaveBeenCalled());
    }
  });

  it("adds a custom parameter, validating client-side first", async () => {
    const c = renderApp(<ConfigurationScreen />);
    const form = await screen.findByRole("form", { name: "Add custom parameter" });
    await userEvent.click(within(form).getByRole("button", { name: "Add parameter" }));
    expect(c.client.createParameter).not.toHaveBeenCalled();
    await userEvent.type(within(form).getByLabelText("Id"), "my_knob");
    await userEvent.type(within(form).getByLabelText("Display name"), "My knob");
    await userEvent.type(within(form).getByLabelText("Default"), "3");
    await userEvent.type(within(form).getByLabelText("Minimum"), "1");
    await userEvent.type(within(form).getByLabelText("Maximum"), "9");
    await userEvent.type(within(form).getByLabelText("Description"), "A test knob.");
    await userEvent.click(within(form).getByRole("button", { name: "Add parameter" }));
    await waitFor(() => expect(c.client.createParameter).toHaveBeenCalledOnce());
    expect(vi.mocked(c.client.createParameter).mock.calls[0]![0]).toMatchObject({ id: "my_knob", type: "int", default: 3 });
  });

  it("shows saved configurations as not supported on a backend without the catalog", async () => {
    renderApp(<ConfigurationScreen />, mockClient({ configurations: reject(missingRoute()) }));
    expect(await screen.findByRole("button", { name: /saved configuration versions/i })).toHaveAttribute("aria-disabled", "true");
  });
});

describe("Experiment Builder (wired)", () => {
  it("submits a background job with an Idempotency-Key and opens it on the Live screen", async () => {
    const c = renderApp(<BuilderScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /run in background/i }));
    await waitFor(() => expect(c.client.submitJob).toHaveBeenCalledOnce());
    const [body, key] = vi.mocked(c.client.submitJob).mock.calls[0]!;
    expect(body).toMatchObject({ algorithm: expect.any(String) });
    expect(key).toMatch(/\S{8,}/);
    await waitFor(() => expect(push).toHaveBeenCalledWith(`/live?job=${fx.jobQueued.id}`));
  });

  it("reuses the Idempotency-Key when the same request is retried after a failure", async () => {
    const submitJob = vi.fn().mockRejectedValueOnce(new ApiError({ kind: "network", message: "down" })).mockResolvedValue(fx.jobQueued);
    renderApp(<BuilderScreen />, mockClient({ submitJob }));
    const btn = await screen.findByRole("button", { name: /run in background/i });
    await userEvent.click(btn);
    await screen.findByText("The background job was not submitted");
    await userEvent.click(btn);
    await waitFor(() => expect(submitJob).toHaveBeenCalledTimes(2));
    expect(submitJob.mock.calls[0]![1]).toBe(submitJob.mock.calls[1]![1]);
  });

  it("lists saved search spaces, or says the backend has none", async () => {
    renderApp(<BuilderScreen />);
    expect(await screen.findByLabelText("Load a saved search space")).toBeVisible();
  });

  it("marks saved search spaces unsupported without /api/search-spaces", async () => {
    renderApp(<BuilderScreen />, mockClient({ searchSpaces: reject(missingRoute()) }));
    expect(await screen.findByRole("button", { name: /saved search spaces/i })).toHaveAttribute("aria-disabled", "true");
  });
});

describe("Live Optimization: background jobs (wired)", () => {
  beforeEach(() => {
    searchParams.current = new URLSearchParams({ job: fx.jobPaused.id });
  });

  it("shows the job, its state and enabled controls only for legal transitions", async () => {
    renderApp(<LiveScreen />);
    expect(await screen.findByTestId("job-panel")).toBeVisible();
    expect(screen.getByTestId("job-status")).toHaveTextContent("paused");
    expect(screen.getByRole("button", { name: "Pause" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Resume" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Cancel job" })).toBeEnabled();
  });

  it("resumes and cancels through the backend", async () => {
    const c = renderApp(<LiveScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await waitFor(() => expect(c.client.resumeJob).toHaveBeenCalledWith(fx.jobPaused.id));
    await userEvent.click(screen.getByRole("button", { name: "Cancel job" }));
    await waitFor(() => expect(c.client.cancelJob).toHaveBeenCalledWith(fx.jobPaused.id));
  });

  it("pauses a running job", async () => {
    const running = { ...fx.jobPaused, status: "running", display_status: "running" };
    const c = renderApp(<LiveScreen />, mockClient({ job: vi.fn(async () => structuredClone(running)) }));
    await userEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(c.client.pauseJob).toHaveBeenCalledWith(fx.jobPaused.id));
  });

  it("surfaces an illegal transition from the backend", async () => {
    renderApp(<LiveScreen />, mockClient({ resumeJob: reject(httpError(409, "invalid_transition", "cannot resume a succeeded job")) }));
    await userEvent.click(await screen.findByRole("button", { name: "Resume" }));
    expect(await screen.findByText("The job could not be changed")).toBeVisible();
    expect(screen.getByText(/cannot resume a succeeded job/)).toBeVisible();
  });

  it("lists jobs with a status filter and pagination, and opens one", async () => {
    const c = renderApp(<LiveScreen />);
    const list = await screen.findByRole("region", { name: "Background jobs" });
    expect(within(list).getAllByRole("link", { name: /open job/i }).length).toBeGreaterThan(0);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "running");
    await waitFor(() => expect(c.client.jobs).toHaveBeenLastCalledWith(expect.objectContaining({ status: "running", offset: 0 }), expect.anything()));
  });

  it("says a job of another tenant does not exist", async () => {
    renderApp(<LiveScreen />, mockClient({ job: reject(httpError(404, "not_found", "job not found")) }));
    expect(await screen.findByText("This job does not exist for your tenant")).toBeVisible();
  });
});

describe("Analytics (wired)", () => {
  it("shows backend importance, caveats and sensitivity", async () => {
    const c = renderApp(<InsightsScreen />);
    const imp = await screen.findByTestId("backend-importance");
    expect(await within(imp).findByRole("region", { name: "Parameter importance" })).toBeVisible();
    expect(await within(imp).findByRole("region", { name: "Parameter sensitivity" })).toBeVisible();
    expect(c.client.parameterImportance).toHaveBeenCalledWith(STUDY, { target: "score" }, expect.anything());
    await userEvent.click(within(imp).getByRole("button", { name: /recompute/i }));
    await waitFor(() => expect(c.client.parameterImportance).toHaveBeenCalledTimes(2));
  });

  it("explains insufficient data instead of ranking", async () => {
    renderApp(<InsightsScreen />, mockClient({ parameterImportance: vi.fn(async () => structuredClone(fx.anImportanceInsufficient)) }));
    expect(await screen.findByText("Not enough usable trials to rank parameters")).toBeVisible();
  });

  it("shows recommendations as hypotheses with confidence and caveats", async () => {
    renderApp(<RecommendationsScreen />);
    const items = await screen.findAllByTestId("recommendation");
    expect(items.length).toBe(fx.anRecommendations.result.recommendations.length);
    expect(screen.getByText("Hypotheses to test, not conclusions")).toBeVisible();
  });

  it("degrades to not-supported without the analytics API", async () => {
    renderApp(
      <InsightsScreen />,
      mockClient({ parameterImportance: reject(missingRoute()), sensitivity: reject(missingRoute()) }),
    );
    expect(await screen.findByRole("button", { name: /parameter importance/i })).toHaveAttribute("aria-disabled", "true");
  });

  it("creates a paired comparison of two same-partition evaluations", async () => {
    const c = renderApp(<CompareScreen />, mockClient({ evaluations: vi.fn(async () => structuredClone(fx.evaluationsStudy)) }));
    const form = await screen.findByRole("form", { name: "Compare evaluations" });
    const [a, b] = fx.evaluationsStudy.items.filter((e) => e.partition === "validation");
    await userEvent.selectOptions(within(form).getByLabelText("Baseline evaluation"), a!.id);
    await userEvent.selectOptions(within(form).getByLabelText("Candidate evaluation"), b!.id);
    await userEvent.click(within(form).getByRole("button", { name: "Compare evaluations" }));
    await waitFor(() => expect(c.client.createComparison).toHaveBeenCalledOnce());
    expect(vi.mocked(c.client.createComparison).mock.calls[0]![0]).toMatchObject({ baseline_evaluation_id: a!.id, candidate_evaluation_id: b!.id });
    expect(await screen.findByTestId("paired-result")).toBeVisible();
  });

  it("refuses to compare evaluations of different partitions before calling the backend", async () => {
    const c = renderApp(<CompareScreen />, mockClient({ evaluations: vi.fn(async () => structuredClone(fx.evaluationsStudy)) }));
    const form = await screen.findByRole("form", { name: "Compare evaluations" });
    const train = fx.evaluationsStudy.items.find((e) => e.partition === "train")!;
    const val = fx.evaluationsStudy.items.find((e) => e.partition === "validation")!;
    await userEvent.selectOptions(within(form).getByLabelText("Baseline evaluation"), train.id);
    await userEvent.selectOptions(within(form).getByLabelText("Candidate evaluation"), val.id);
    await userEvent.click(within(form).getByRole("button", { name: "Compare evaluations" }));
    expect(await within(form).findByText("Both evaluations must be on the same partition.")).toBeVisible();
    expect(c.client.createComparison).not.toHaveBeenCalled();
  });

  it("generates an analytics report", async () => {
    const c = renderApp(<ReportsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /generate analytics report/i }));
    await waitFor(() => expect(c.client.generateReportAnalytics).toHaveBeenCalledWith(STUDY));
    expect(await screen.findByTestId("analytics-report-body")).toBeVisible();
  });
});

describe("Studies list (wired)", () => {
  it("lists the tenant's studies from GET /api/optimization with pagination", async () => {
    const studies = vi.fn(async () => structuredClone({ ...fx.studiesList, total: 14 }));
    renderApp(<OverviewScreen />, mockClient({ studies }));
    const list = await screen.findByRole("list", { name: "Studies" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(fx.studiesList.items.length);
    expect(studies).toHaveBeenCalledWith({ limit: 6, offset: 0 }, expect.anything());
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(studies).toHaveBeenLastCalledWith({ limit: 6, offset: 6 }, expect.anything()));
  });

  it("falls back to browser-remembered studies when the endpoint does not exist", async () => {
    renderApp(<OverviewScreen />);
    expect(await screen.findByText(/no GET \/api\/optimization yet/i)).toBeVisible();
  });
});

describe("401 / 403 / 429 states", () => {
  it("401 asks for an API key and offers to open the dialog", async () => {
    const opened = vi.fn();
    window.addEventListener("ragoptima:open-api-key", opened);
    renderApp(<LiveScreen />, mockClient({ jobs: reject(httpError(401, "unauthorized", "missing or invalid X-API-Key")) }));
    searchParams.current = new URLSearchParams();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("API key required");
    await userEvent.click(within(alert).getByRole("button", { name: /enter api key/i }));
    expect(opened).toHaveBeenCalled();
    window.removeEventListener("ragoptima:open-api-key", opened);
  });

  it("403 names the role needed", async () => {
    searchParams.current = new URLSearchParams({ job: fx.jobPaused.id });
    renderApp(<LiveScreen />, mockClient({ pauseJob: reject(httpError(403, "forbidden", "role 'viewer' lacks permission 'run'")), job: vi.fn(async () => ({ ...structuredClone(fx.jobPaused), status: "running", display_status: "running" })) }));
    await userEvent.click(await screen.findByRole("button", { name: "Pause" }));
    expect(await screen.findByText("Permission denied")).toBeVisible();
    expect(screen.getByText(/needs the “operator” role/)).toBeVisible();
  });

  it("429 shows Retry-After", async () => {
    searchParams.current = new URLSearchParams();
    const e = new ApiError({ kind: "http", status: 429, code: "rate_limited", message: "slow down", retryAfterS: 7 });
    renderApp(<LiveScreen />, mockClient({ jobs: reject(e) }));
    expect(await screen.findByText(/Try again in 7 s/)).toBeVisible();
  });
});
