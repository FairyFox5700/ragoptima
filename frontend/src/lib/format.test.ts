import { describe, expect, it } from "vitest";
import { fmtDate, fmtDuration, fmtMetric, fmtNumber, fmtParamValue, fmtSigned, metricMeta, titleCase } from "./format";

describe("format", () => {
  it("formats metrics by kind and never fabricates missing values", () => {
    expect(fmtMetric("answer_correctness", 0.64219)).toBe("0.642");
    expect(fmtMetric("p95_latency_ms", 2003.6)).toBe("2,004 ms");
    expect(fmtMetric("cost_per_query", 0.00222)).toBe("$0.00222");
    expect(fmtMetric("cost_per_query", null)).toBe("—");
    expect(fmtMetric("some_new_metric", 3.14159)).toBe("3.142");
  });
  it("per-case comparison metrics (latency_ms, cost) are lower-is-better, so a rise is never shown as a gain", () => {
    expect(metricMeta("latency_ms").higherIsBetter).toBe(false);
    expect(metricMeta("cost").higherIsBetter).toBe(false);
    expect(fmtMetric("input_tokens", 3725.54)).toBe("3,725.5");
  });
  it("knows metric direction", () => {
    expect(metricMeta("hallucination_rate").higherIsBetter).toBe(false);
    expect(metricMeta("faithfulness").higherIsBetter).toBe(true);
  });
  it("numbers, signs, params, titles", () => {
    expect(fmtNumber(1234567)).toBe("1,234,567");
    expect(fmtNumber(undefined)).toBe("—");
    expect(fmtSigned(0.1234)).toBe("+0.123");
    expect(fmtSigned(-0.5)).toBe("-0.500");
    expect(fmtParamValue(true)).toBe("on");
    expect(fmtParamValue("hybrid")).toBe("hybrid");
    expect(titleCase("quality_first")).toBe("Quality first");
  });
  it("dates and durations", () => {
    expect(fmtDate("2026-12-27T23:26:55.294927")).toBe("2026-12-27 23:26 UTC");
    expect(fmtDate(null)).toBe("—");
    expect(fmtDuration(75)).toBe("1m 15s");
    expect(fmtDuration(9)).toBe("9s");
  });
});
