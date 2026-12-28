import "@/test/next-mocks";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { demoStore } from "@/lib/stores";
import { fx } from "@/test/fixtures";
import { missingRoute, mockClient, renderApp } from "@/test/render";
import { push, replace, searchParams } from "@/test/next-mocks";
import { BuilderScreen } from "./builder";
import { OverviewScreen } from "./overview";

const APP = fx.targetApplications.items.find((a) => a.name === "contracts-rag")!;
const OTHER_APP = fx.targetApplications.items.find((a) => a.name === "other-rag")!;
const DS = fx.targetDatasets.items.find((d) => !d.builtin)!;
const SPACES = Object.fromEntries(fx.targetSearchSpaces.items.map((s) => [s.name, s]));
const LINKED = SPACES["topk-for-contracts"]!;
const FREE = SPACES["narrow-topk"]!;
const OTHER_SPACE = SPACES["other-app-space"]!;

const reject = (e: unknown) =>
  vi.fn(async () => {
    throw e;
  });

/** A backend with registered targets (recorded payloads of the current backend). */
function targetClient(over: Record<string, unknown> = {}) {
  return mockClient({
    applications: vi.fn(async () => structuredClone(fx.targetApplications)),
    datasets: vi.fn(async () => structuredClone(fx.targetDatasets)),
    datasetVersions: vi.fn(async () => structuredClone(fx.targetDatasetVersions)),
    searchSpaces: vi.fn(async () => structuredClone(fx.targetSearchSpaces)),
    searchSpaceVersions: vi.fn(async () => structuredClone(fx.targetSearchSpaceVersions)),
    applicationCapabilities: vi.fn(async () => structuredClone(fx.targetApplicationCapabilities)),
    ...over,
  });
}

beforeEach(() => {
  push.mockClear();
  replace.mockClear();
  searchParams.current = new URLSearchParams();
  demoStore.set(false);
});

const pick = (label: string, value: string) => userEvent.selectOptions(screen.getByLabelText(label), value);

async function ready() {
  await screen.findByLabelText("Application");
  await waitFor(() => expect(screen.getByLabelText("Dataset")).toBeEnabled());
}

describe("Experiment Builder: registered targets", () => {
  it("keeps the demo defaults: no target fields are sent unless chosen", async () => {
    const c = renderApp(<BuilderScreen />, targetClient());
    await ready();
    expect(screen.getByTestId("target-summary")).toHaveTextContent("built-in demo application · built-in demo dataset · built-in demo search space");
    await userEvent.click(screen.getByRole("button", { name: /run in background/i }));
    await waitFor(() => expect(c.client.submitJob).toHaveBeenCalledOnce());
    const body = vi.mocked(c.client.submitJob).mock.calls[0]![0] as Record<string, unknown>;
    for (const k of ["application_id", "dataset_id", "dataset_version", "search_space_id", "search_space_version"]) expect(body).not.toHaveProperty(k);
    expect(body.search_space).toBe("demo");
  });

  it("lists only registered applications and datasets (the built-in ones are the defaults)", async () => {
    renderApp(<BuilderScreen />, targetClient());
    await ready();
    const app = screen.getByLabelText("Application");
    const options = within(app).getAllByRole("option").map((o) => o.textContent);
    expect(options[0]).toMatch(/Built-in simulated demo application/);
    expect(options.join("|")).toContain("contracts-rag");
    expect(options.join("|")).not.toContain("synthetic-legal-demo");
    const ds = within(screen.getByLabelText("Dataset")).getAllByRole("option").map((o) => o.textContent);
    expect(ds.join("|")).toContain(DS.name);
    expect(ds.join("|")).not.toContain("demo-synthetic-legal");
  });

  it("sends application, dataset and pinned version in the synchronous StartRequest", async () => {
    const c = renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Application", APP.id);
    expect(await screen.findByTestId("target-app-details")).toHaveTextContent(/Tunable on this application: 2 parameters \(chunk_size, top_k\)/);
    await pick("Dataset", DS.id);
    // the current version is pinned explicitly
    await waitFor(() => expect(screen.getByLabelText("Dataset version")).toHaveValue(String(DS.current_version)));
    expect(screen.getByText("Versions are pinned")).toBeVisible();
    expect(screen.getByText(/Versions are immutable/)).toBeVisible();
    // choosing a registered application leaves the demo search space (the backend would refuse it): a space is needed
    expect(screen.getByLabelText("Search space", { exact: true })).toHaveValue("custom");
    await userEvent.click(screen.getByRole("button", { name: "Start optimization" }));
    expect(await screen.findByText(/Select at least one parameter to tune/)).toBeVisible();
    expect(c.client.startOptimization).not.toHaveBeenCalled();
    await pick("Search space", "saved");
    await pick("Saved search space", FREE.id);
    await userEvent.click(screen.getByRole("button", { name: "Start optimization" }));
    await waitFor(() => expect(c.client.startOptimization).toHaveBeenCalledOnce());
    expect(vi.mocked(c.client.startOptimization).mock.calls[0]![0]).toMatchObject({
      application_id: APP.id,
      dataset_id: DS.id,
      dataset_version: DS.current_version,
      search_space: "demo",
      search_space_id: FREE.id,
      search_space_version: FREE.current_version,
    });
  });

  it("the built-in demo search space is refused with a registered application, before any request", async () => {
    const c = renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Application", APP.id);
    await pick("Search space", "demo");
    await userEvent.click(screen.getByRole("button", { name: "Start optimization" }));
    expect(await screen.findByText(/names parameters a registered application does not support/)).toBeVisible();
    expect(c.client.startOptimization).not.toHaveBeenCalled();
  });

  it("lets an older dataset version be pinned, and the current one be left to the backend", async () => {
    const c = renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Dataset", DS.id);
    await waitFor(() => expect(within(screen.getByLabelText("Dataset version")).getAllByRole("option").length).toBeGreaterThan(2));
    await pick("Dataset version", "1");
    expect(screen.getByTestId("target-summary")).toHaveTextContent("v1");
    await userEvent.click(screen.getByRole("button", { name: /run in background/i }));
    await waitFor(() => expect(c.client.submitJob).toHaveBeenCalled());
    expect(vi.mocked(c.client.submitJob).mock.calls[0]![0]).toMatchObject({ dataset_id: DS.id, dataset_version: 1 });
    await pick("Dataset version", "");
    expect(screen.getByTestId("target-summary")).toHaveTextContent("current version");
    await userEvent.click(screen.getByRole("button", { name: /run in background/i }));
    await waitFor(() => expect(c.client.submitJob).toHaveBeenCalledTimes(2));
    const second = vi.mocked(c.client.submitJob).mock.calls[1]![0] as Record<string, unknown>;
    expect(second.dataset_id).toBe(DS.id);
    expect(second).not.toHaveProperty("dataset_version");
  });

  it("submits a saved search space + version in a background job (and no inline space)", async () => {
    const c = renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Application", APP.id);
    await pick("Search space", "saved");
    await pick("Saved search space", LINKED.id);
    await waitFor(() => expect(screen.getByLabelText("Search-space version")).toHaveValue(String(LINKED.current_version)));
    await pick("Search-space version", "1");
    await userEvent.click(screen.getByRole("button", { name: /run in background/i }));
    await waitFor(() => expect(c.client.submitJob).toHaveBeenCalledOnce());
    const [body, key] = vi.mocked(c.client.submitJob).mock.calls[0]!;
    expect(body).toMatchObject({ application_id: APP.id, search_space: "demo", search_space_id: LINKED.id, search_space_version: 1 });
    expect(key).toMatch(/\S{8,}/);
    await waitFor(() => expect(push).toHaveBeenCalledWith(`/live?job=${fx.jobQueued.id}`));
  });

  it("filters saved search spaces to those compatible with the chosen application", async () => {
    renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Search space", "saved");
    const names = () => within(screen.getByLabelText("Saved search space")).getAllByRole("option").map((o) => o.textContent ?? "");
    // built-in demo application: unlinked spaces and those linked to the demo app
    expect(names().join("|")).toContain(FREE.name);
    expect(names().join("|")).not.toContain(LINKED.name);
    expect(names().join("|")).not.toContain(OTHER_SPACE.name);
    await pick("Application", APP.id);
    expect(names().join("|")).toContain(LINKED.name);
    expect(names().join("|")).toContain(FREE.name);
    expect(names().join("|")).not.toContain(OTHER_SPACE.name);
    expect(screen.getByText(/hidden because/)).toBeVisible();
    await pick("Application", OTHER_APP.id);
    expect(names().join("|")).toContain(OTHER_SPACE.name);
    expect(names().join("|")).not.toContain(LINKED.name);
  });

  it("clears a chosen saved search space when a different application makes it incompatible", async () => {
    renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Application", APP.id);
    await pick("Search space", "saved");
    await pick("Saved search space", LINKED.id);
    await pick("Application", OTHER_APP.id);
    expect(await screen.findByText("Search space changed")).toBeVisible();
    expect(screen.getByLabelText("Search space", { exact: true })).toHaveValue("custom"); // a registered application never gets the demo space
    expect(screen.getByTestId("target-summary")).toHaveTextContent("custom search space (inline)");
  });

  it("requires a saved search space to be chosen before submitting one", async () => {
    const c = renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Search space", "saved");
    await userEvent.click(screen.getByRole("button", { name: "Start optimization" }));
    expect(await screen.findByText(/Choose a saved search space/)).toBeVisible();
    expect(c.client.startOptimization).not.toHaveBeenCalled();
  });

  it("warns when the chosen dataset version has no holdout cases", async () => {
    const stats = { ...structuredClone(fx.datasetStatistics), partitions: { train: 10, validation: 5, holdout: 0 } };
    renderApp(<BuilderScreen />, targetClient({ datasetStats: vi.fn(async () => structuredClone(stats)) }));
    await ready();
    await pick("Dataset", DS.id);
    expect(await screen.findByText("This version cannot be used for a study")).toBeVisible();
    expect(screen.getByText(/none in: holdout/)).toBeVisible();
  });

  it("restricts the custom search space to the application's own capabilities", async () => {
    renderApp(<BuilderScreen />, targetClient());
    await ready();
    await pick("Application", APP.id);
    await pick("Search space", "custom");
    // chunking_strategy is not mapped by the connector: its checkbox is disabled and badged
    const unsupported = await screen.findAllByText("unsupported");
    expect(unsupported.length).toBeGreaterThan(0);
  });

  it("shows the backend's refusal of a background job next to the form (recorded 422)", async () => {
    const e = fx.targetErrSpaceMismatch.error;
    const submitJob = reject(new ApiError({ kind: "http", status: 422, code: e.code, message: e.message }));
    renderApp(<BuilderScreen />, targetClient({ submitJob }));
    await ready();
    await pick("Application", APP.id);
    await pick("Search space", "saved");
    await pick("Saved search space", FREE.id);
    await userEvent.click(screen.getByRole("button", { name: /run in background/i }));
    const alert = await screen.findByText("The background job was not submitted");
    expect(alert).toBeVisible();
    expect(screen.getByText(/belongs to application/)).toBeVisible();
  });

  it("demo mode pins the built-in targets and sends none", async () => {
    demoStore.set(true);
    const c = renderApp(<BuilderScreen />, targetClient());
    expect(await screen.findByText("Demo mode pins the built-in targets")).toBeVisible();
    expect(screen.queryByLabelText("Application")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /run in background/i }));
    await waitFor(() => expect(c.client.submitJob).toHaveBeenCalled());
    expect(vi.mocked(c.client.submitJob).mock.calls[0]![0]).not.toHaveProperty("application_id");
  });

  it("degrades to 'not yet supported' on a backend without the catalog API", async () => {
    renderApp(<BuilderScreen />, mockClient({ applications: reject(missingRoute()), datasets: reject(missingRoute()) }));
    expect(await screen.findByRole("button", { name: /registered targets/i })).toHaveAttribute("aria-disabled", "true");
    expect(screen.queryByLabelText("Application")).toBeNull();
  });
});

describe("Studies list shows the registered targets", () => {
  it("lists the study's registered application, dataset and version", async () => {
    renderApp(<OverviewScreen />, mockClient({ studies: vi.fn(async () => structuredClone(fx.targetStudiesList)) }));
    const targets = await screen.findAllByTestId("study-target");
    expect(targets).toHaveLength(fx.targetStudiesList.items.length);
    expect(targets[0]).toHaveTextContent(/registered application c5184295 · dataset 47776d60 v1 · saved search space ee53579d/);
  });
});
