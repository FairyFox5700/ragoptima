import { describe, expect, it } from "vitest";
import { fx } from "@/test/fixtures";
import { Study } from "@/lib/api/schemas";
import { protocolStages } from "./protocol";

const done = Study.parse(fx.study);

describe("protocolStages", () => {
  it("no study: everything pending", () => {
    expect(protocolStages(null).every((s) => s.state === "pending")).toBe(true);
  });
  it("completed study with a holdout verdict", () => {
    const st = Object.fromEntries(protocolStages(done).map((s) => [s.id, s.state]));
    expect(st).toEqual({ baseline: "done", search: "done", validation: "done", holdout: "done", verdict: "done", export: "manual" });
  });
  it("running study: search is active, later stages pending", () => {
    const st = Object.fromEntries(protocolStages({ ...done, status: "running", summary: null, stop_reason: null }).map((s) => [s.id, s.state]));
    expect(st).toMatchObject({ baseline: "done", search: "active", validation: "pending", holdout: "pending", verdict: "pending", export: "pending" });
  });
  it("finished without a winner: validation/holdout are skipped, not 'done'", () => {
    const noWinner = { ...done, summary: { ...done.summary!, winner_config_id: undefined, winner_config: undefined, holdout_evaluation_id: undefined, verdict: undefined, note: "no candidate satisfied the constraints on the validation set" } };
    const st = Object.fromEntries(protocolStages(noWinner).map((s) => [s.id, s.state]));
    expect(st).toMatchObject({ validation: "skipped", holdout: "skipped", verdict: "skipped", export: "pending" });
  });
});
