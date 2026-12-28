import { describe, expect, it } from "vitest";
import { activeNav, NAV } from "./nav";

describe("navigation", () => {
  it("exposes exactly the 11 product screens with unique routes", () => {
    expect(NAV).toHaveLength(11);
    expect(new Set(NAV.map((n) => n.href)).size).toBe(11);
    expect(NAV.map((n) => n.label)).toEqual([
      "Overview", "Applications", "Configuration Studio", "Dataset Studio", "Experiment Builder", "Live Optimization",
      "Experiment Explorer", "Comparison Studio", "Parameter Insights", "Recommendations", "Reports",
    ]);
  });
  it("activeNav", () => {
    expect(activeNav("/")?.label).toBe("Overview");
    expect(activeNav("/experiments/new")?.label).toBe("Experiment Builder");
    expect(activeNav("/reports")?.label).toBe("Reports");
  });
});
