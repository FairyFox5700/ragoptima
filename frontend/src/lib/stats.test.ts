import { describe, expect, it } from "vitest";
import { mean, pearson, ranks, spearman } from "./stats";

describe("stats", () => {
  it("mean", () => {
    expect(mean([])).toBeNull();
    expect(mean([1, 2, 3, 6])).toBe(3);
  });
  it("ranks average ties", () => expect(ranks([10, 20, 20, 30])).toEqual([1, 2.5, 2.5, 4]));
  it("pearson of a perfect line is 1, constant is null", () => {
    expect(pearson([1, 2, 3], [2, 4, 6])).toBeCloseTo(1, 12);
    expect(pearson([1, 1, 1], [1, 2, 3])).toBeNull();
  });
  it("spearman is rank based (monotone but non-linear = 1)", () => {
    expect(spearman([1, 2, 3, 4, 5], [1, 4, 9, 16, 1000])).toBeCloseTo(1, 12);
    expect(spearman([1, 2, 3, 4], [4, 3, 2, 1])).toBeCloseTo(-1, 12);
  });
  it("spearman needs ≥ 3 points", () => expect(spearman([1, 2], [1, 2])).toBeNull());
});
