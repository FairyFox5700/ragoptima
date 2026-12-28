import { describe, expect, it } from "vitest";
import { fx } from "@/test/fixtures";
import { ParameterList } from "@/lib/api/schemas";
import { changedKeys, defaultsOf, isActive } from "./registry";

const params = ParameterList.parse(fx.parameters);
const byId = (id: string) => params.find((p) => p.id === id)!;

describe("registry helpers (mirror ConfigurationRegistry)", () => {
  it("defaults", () => {
    const d = defaultsOf(params);
    expect(d.chunk_size).toBe(1000);
    expect(d.retrieval_strategy).toBe("dense");
  });
  it("bm25_weight is active only for hybrid retrieval", () => {
    const d = defaultsOf(params);
    expect(isActive(byId("bm25_weight"), d, params)).toBe(false);
    expect(isActive(byId("bm25_weight"), { ...d, retrieval_strategy: "hybrid" }, params)).toBe(true);
  });
  it("reranker pool depends on reranker_enabled", () => {
    const d = defaultsOf(params);
    expect(isActive(byId("reranker_candidate_pool"), d, params)).toBe(false);
    expect(isActive(byId("reranker_candidate_pool"), { ...d, reranker_enabled: true }, params)).toBe(true);
  });
  it("changedKeys", () => expect(changedKeys({ a: 1, b: 2 }, { a: 1, b: 3, c: 1 })).toEqual(["b", "c"]));
});
