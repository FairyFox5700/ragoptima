import { describe, expect, it } from "vitest";
import { apiOrigin, normalizeBaseUrl } from "./config";
import { buildCsp } from "./csp";

describe("CSP", () => {
  it("production policy is nonce-based with no unsafe-inline / unsafe-eval", () => {
    const csp = buildCsp({ nonce: "abc", isDev: false, apiBase: "https://api.example.com" });
    expect(csp).toContain("script-src 'self' 'nonce-abc' 'strict-dynamic'");
    expect(csp).toContain("style-src 'self' 'nonce-abc'");
    expect(csp).not.toContain("unsafe-inline");
    expect(csp).not.toContain("unsafe-eval");
    expect(csp).toContain("connect-src 'self' https://api.example.com");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");
  });
  it("relative API base (proxy mode) adds no extra connect origin", () => {
    expect(buildCsp({ nonce: "n", isDev: false, apiBase: "/backend" })).toContain("connect-src 'self';");
  });
  it("dev policy allows eval/ws only in development", () => {
    const csp = buildCsp({ nonce: "n", isDev: true, apiBase: "http://127.0.0.1:8000" });
    expect(csp).toContain("'unsafe-eval'");
    expect(csp).toContain("ws:");
  });
  it("base URL normalisation", () => {
    expect(normalizeBaseUrl(undefined)).toBe("http://127.0.0.1:8000");
    expect(normalizeBaseUrl("  https://x.io/// ")).toBe("https://x.io");
    expect(normalizeBaseUrl("/backend/")).toBe("/backend");
    expect(apiOrigin("https://x.io:9000/api")).toBe("https://x.io:9000");
    expect(apiOrigin("/backend")).toBeNull();
  });
});
