import "@/test/next-mocks";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { rememberStudy } from "@/lib/stores";
import { fx } from "@/test/fixtures";
import { mockClient, networkDown, renderApp } from "@/test/render";
import { push, replace, searchParams } from "@/test/next-mocks";
import { ApplicationsScreen } from "./applications";
import { BuilderScreen } from "./builder";
import { CompareScreen } from "./compare";
import { ConfigurationScreen } from "./configuration";
import { DatasetsScreen } from "./datasets";
import { ExplorerScreen } from "./explorer";
import { InsightsScreen } from "./insights";
import { LiveScreen } from "./live";
import { OverviewScreen } from "./overview";
import { RecommendationsScreen } from "./recommendations";
import { ReportsScreen } from "./reports";

const STUDY = fx.study.id;

beforeEach(() => {
  push.mockClear();
  replace.mockClear();
  searchParams.current = new URLSearchParams({ study: STUDY });
});

describe("Overview", () => {
  it("renders backend-provided health, dataset and the latest baseline metrics", async () => {
    renderApp(<OverviewScreen />);
    expect(await screen.findByText("Healthy")).toBeVisible();
    expect(screen.getByText("145")).toBeVisible();
    const table = await screen.findByRole("region", { name: "Baseline metrics" });
    expect(within(table).getByText(/Answer correctness/)).toBeVisible();
    const latest = fx.evaluations.items.at(-1)!; // mock ignores paging, so the last returned item is "latest"
    expect(within(table).getByText(latest.metrics.answer_correctness!.toFixed(3))).toBeVisible(); // value from the recorded backend payload
  });

  it("shows a retryable error when the backend is down", async () => {
    renderApp(<OverviewScreen />, mockClient({ health: vi.fn(async () => { throw networkDown(); }) }));
    expect((await screen.findAllByText("Backend unreachable")).length).toBeGreaterThan(0);
  });

  it("running a baseline calls POST /evaluations/baseline", async () => {
    const c = renderApp(<OverviewScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /run baseline evaluation/i }));
    await waitFor(() => expect(c.client.runBaseline).toHaveBeenCalledOnce());
  });

  it("lists remembered studies with their live status", async () => {
    rememberStudy({ id: STUDY, name: "fx-run" });
    renderApp(<OverviewScreen />);
    expect(await screen.findByText("fx-run")).toBeVisible();
    expect(await screen.findByText("completed")).toBeVisible();
  });
});

describe("Applications", () => {
  it("shows the backend's default application and the registered applications", async () => {
    renderApp(<ApplicationsScreen />);
    expect(await screen.findByText("Healthy")).toBeVisible();
    expect(screen.getAllByText("chunk_size").length).toBeGreaterThan(0);
    const list = await screen.findByRole("list", { name: "Applications" });
    expect(within(list).getByText("contracts-rag")).toBeVisible();
    expect(within(list).getByText("synthetic-legal-demo")).toBeVisible();
    expect(screen.getByRole("button", { name: "Register application" })).toBeEnabled();
  });
  it("surfaces an auth failure", async () => {
    const e = new ApiError({ kind: "http", status: 401, code: "unauthorized", message: "missing or invalid X-API-Key" });
    renderApp(<ApplicationsScreen />, mockClient({ capabilities: vi.fn(async () => { throw e; }) }));
    expect(await screen.findByText("API key required")).toBeVisible();
  });
});

describe("Configuration Studio", () => {
  it("renders registry parameters, disables inactive ones, and validates via the backend", async () => {
    const c = renderApp(<ConfigurationScreen />);
    expect(await screen.findByLabelText("Chunk size")).toHaveValue(1000);
    expect(screen.getByLabelText("BM25 weight")).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("Retrieval strategy"), "hybrid");
    expect(screen.getByLabelText("BM25 weight")).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: /validate with backend/i }));
    await waitFor(() => expect(c.client.validateConfig).toHaveBeenCalledOnce());
    const sent = (c.client.validateConfig as ReturnType<typeof vi.fn>).mock.calls[0]![0] as Record<string, unknown>;
    expect(sent).toMatchObject({ chunk_size: 1000, retrieval_strategy: "hybrid", bm25_weight: 0.5, reranker_enabled: false });
    expect(await screen.findByText("Valid configuration")).toBeVisible();
  });

  it("shows backend validation errors", async () => {
    renderApp(<ConfigurationScreen />, mockClient({ validateConfig: vi.fn(async () => structuredClone(fx.validateBad)) }));
    await userEvent.click(await screen.findByRole("button", { name: /validate with backend/i }));
    expect(await screen.findByText("Invalid configuration")).toBeVisible();
    expect(screen.getByText(/chunk_size: 100 outside/)).toBeVisible();
  });

  it("blocks validation for non-numeric input and lists changes vs defaults", async () => {
    renderApp(<ConfigurationScreen />);
    const top = await screen.findByLabelText("Top K");
    await userEvent.clear(top);
    expect(screen.getByRole("button", { name: /validate with backend/i })).toBeDisabled();
    await userEvent.type(top, "7");
    expect(screen.getByRole("button", { name: /validate with backend/i })).toBeEnabled();
    expect(screen.getByText("top_k")).toBeVisible();
  });
});

describe("Dataset Studio", () => {
  it("renders statistics, partitions and quality issues of the selected dataset from the backend", async () => {
    renderApp(<DatasetsScreen />);
    expect(await screen.findByText("synthetic-legal-v1")).toBeVisible();
    expect(screen.getByText("missing_ground_truth")).toBeVisible();
    expect(screen.getByRole("form", { name: "Create dataset" })).toBeVisible();
  });
  it("loading then error state", async () => {
    renderApp(<DatasetsScreen />, mockClient({ datasets: vi.fn(async () => { throw networkDown(); }) }));
    expect(screen.getByRole("status")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Backend unreachable");
  });
});

describe("Experiment Builder", () => {
  it("submits a validated request to the run provider and navigates to Live", async () => {
    const c = renderApp(<BuilderScreen />);
    await screen.findByLabelText("Study name");
    await userEvent.clear(screen.getByLabelText("Max trials"));
    await userEvent.type(screen.getByLabelText("Max trials"), "12");
    await userEvent.click(screen.getByRole("button", { name: /start optimization/i }));
    await waitFor(() => expect(c.client.startOptimization).toHaveBeenCalledOnce());
    expect((c.client.startOptimization as ReturnType<typeof vi.fn>).mock.calls[0]![0]).toMatchObject({ algorithm: "tpe", mode: "quality_first", max_trials: 12, search_space: "demo" });
    expect(push).toHaveBeenCalledWith("/live");
  });

  it("does not call the backend when the form is invalid", async () => {
    const c = renderApp(<BuilderScreen />);
    await userEvent.clear(await screen.findByLabelText("Max trials"));
    await userEvent.click(screen.getByRole("button", { name: /start optimization/i }));
    expect(await screen.findAllByRole("alert")).not.toHaveLength(0);
    expect(c.client.startOptimization).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  it("selecting NSGA-II switches to custom objectives with two rows", async () => {
    renderApp(<BuilderScreen />);
    await userEvent.selectOptions(await screen.findByLabelText("Search algorithm"), "nsga2");
    expect(screen.getByLabelText("Optimization mode")).toBeDisabled();
    expect(screen.getAllByLabelText("Metric")).toHaveLength(2);
  });

  it("offers recurring schedules as unsupported (no endpoint) but runs background jobs for real", async () => {
    renderApp(<BuilderScreen />);
    expect(await screen.findByRole("button", { name: /recurring schedule/i })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: /run in background/i })).toBeEnabled();
  });
});

describe("Live Optimization", () => {
  it("empty state without any study", async () => {
    searchParams.current = new URLSearchParams();
    renderApp(<LiveScreen />);
    expect(await screen.findByText("No study is running")).toBeVisible();
  });

  it("shows trial progress for the latest study and explains that synchronous studies cannot be paused", async () => {
    rememberStudy({ id: STUDY, name: "fx-run" });
    const running = { ...fx.study, status: "running", n_trials: 3, summary: null, stop_reason: null };
    renderApp(<LiveScreen />, mockClient({ study: vi.fn(async () => structuredClone(running)) }));
    await waitFor(() => expect(screen.getByTestId("run-status")).toHaveTextContent("running"));
    expect(await screen.findByRole("progressbar", { name: "Trials used" })).toHaveAttribute("aria-valuenow", "3");
    expect(screen.getByText(/runs synchronously and can only be waited out/i)).toBeVisible();
    expect(await screen.findByRole("img", { name: /Scalar score per trial/ })).toBeInTheDocument();
  });
});

describe("Experiment Explorer", () => {
  it("lists trials from the backend with server-side sort params and opens a detail dialog", async () => {
    const c = renderApp(<ExplorerScreen />);
    const table = await screen.findByRole("region", { name: "Trials" });
    expect(within(table).getAllByRole("row")).toHaveLength(fx.trials.items.length + 1);
    await userEvent.selectOptions(screen.getByLabelText("Sort by"), "score");
    await userEvent.selectOptions(screen.getByLabelText("Order"), "desc");
    await waitFor(() => expect(c.client.trials).toHaveBeenLastCalledWith(STUDY, expect.objectContaining({ sort: "score", order: "desc", limit: 20, offset: 0 }), expect.anything()));
    await userEvent.click(screen.getAllByRole("button", { name: /details for trial/i })[0]!);
    expect(await screen.findByRole("dialog")).toHaveTextContent("Configuration");
  });

  it("asks for a study when none is selected", async () => {
    searchParams.current = new URLSearchParams();
    renderApp(<ExplorerScreen />);
    expect(await screen.findByText("No study selected")).toBeVisible();
  });

  it("explains an unknown study id (404)", async () => {
    const e = new ApiError({ kind: "http", status: 404, code: "not_found", message: "study 'x' not found" });
    renderApp(<ExplorerScreen />, mockClient({ study: vi.fn(async () => { throw e; }) }));
    expect(await screen.findByText(/does not exist on the connected backend/)).toBeVisible();
  });
});

describe("Comparison Studio", () => {
  it("renders the recorded holdout comparison including regressions", async () => {
    renderApp(<CompareScreen />);
    const t = await screen.findByRole("region", { name: "Holdout metric comparison" });
    expect(within(t).getByText("Answer correctness")).toBeVisible();
    expect(screen.getByText(/Holdout comparison · 37 unseen cases/)).toBeVisible();
    expect(screen.getAllByText("regression").length).toBeGreaterThan(0);
  });
  it("404 'no holdout comparison' becomes an empty state, not an error", async () => {
    const e = new ApiError({ kind: "http", status: 404, code: "not_found", message: "no holdout comparison exists for this study" });
    renderApp(<CompareScreen />, mockClient({ comparison: vi.fn(async () => { throw e; }) }));
    expect(await screen.findByText("No holdout comparison for this study")).toBeVisible();
  });
});

describe("Parameter Insights", () => {
  it("computes descriptive statistics from the fetched trials and flags weak evidence", async () => {
    renderApp(<InsightsScreen />);
    expect(await screen.findByText("Descriptive, not causal")).toBeVisible();
    expect(await screen.findByRole("img", { name: /Strongest association/ })).toBeInTheDocument();
    expect(screen.getAllByText("too few trials").length).toBeGreaterThan(0);
    expect(await screen.findByTestId("backend-importance")).toBeVisible();
    expect(await screen.findByRole("region", { name: "Parameter importance" })).toBeVisible();
  });
});

describe("Recommendations", () => {
  it("shows the backend verdict and requires an approver before exporting", async () => {
    const c = renderApp(<RecommendationsScreen />);
    expect(await screen.findByTestId("verdict-text")).toHaveTextContent("regressions were detected");
    await userEvent.click(screen.getByRole("button", { name: /approve & export/i }));
    expect(await screen.findByText(/name is required/i)).toBeVisible();
    expect(c.client.exportConfig).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Approved by"), "QA Reviewer");
    await userEvent.click(screen.getByRole("button", { name: /approve & export/i }));
    await waitFor(() => expect(c.client.exportConfig).toHaveBeenCalledWith(STUDY, { format: "yaml", approved_by: "QA Reviewer" }));
    expect(await screen.findByText(/was not applied to any production system/i)).toBeVisible();
    expect(screen.getByRole("button", { name: /apply to production/i })).toHaveAttribute("aria-disabled", "true");
  });
  it("surfaces export_refused from the backend", async () => {
    const e = new ApiError({ kind: "http", status: 403, code: "export_refused", message: "no holdout validation exists for this study" });
    renderApp(<RecommendationsScreen />, mockClient({ exportConfig: vi.fn(async () => { throw e; }) }));
    await userEvent.type(await screen.findByLabelText("Approved by"), "x");
    await userEvent.click(screen.getByRole("button", { name: /approve & export/i }));
    expect(await screen.findByText(/no holdout validation exists/)).toBeVisible();
  });
  it("no winner → empty state, no export form", async () => {
    renderApp(<RecommendationsScreen />, mockClient({ report: vi.fn(async () => ({ ...structuredClone(fx.report), winner: null, holdout: null, verdict: null })) }));
    expect(await screen.findByText(/no validated winner/i)).toBeVisible();
    expect(screen.queryByLabelText("Approved by")).toBeNull();
  });
});

describe("Reports", () => {
  it("renders the full report: verdict, holdout table, limitations", async () => {
    renderApp(<ReportsScreen />);
    expect(await screen.findByTestId("report")).toBeVisible();
    expect(screen.getByRole("region", { name: "Holdout baseline vs winner" })).toBeVisible();
    expect(screen.getByText(/only one holdout evaluation was made/i)).toBeVisible();
    expect(screen.getByRole("button", { name: /server-rendered pdf/i })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("list", { name: "Optimization protocol" })).toBeInTheDocument();
  });
});
