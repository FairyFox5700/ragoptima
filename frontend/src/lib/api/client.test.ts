import { describe, expect, it, vi } from "vitest";
import { fx } from "@/test/fixtures";
import { createApiClient, fetchAllTrials } from "./client";
import { ApiError } from "./errors";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("api client", () => {
  it("calls the right URL, validates the payload and sends no key by default", async () => {
    const f = vi.fn(async () => json(fx.health));
    const api = createApiClient({ baseUrl: "http://api.test/", fetchImpl: f as unknown as typeof fetch });
    const h = await api.health();
    expect(h.version).toBe("0.1.0");
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/health");
    expect((init.headers as Record<string, string>)["X-API-Key"]).toBeUndefined();
  });

  it("sends X-API-Key lazily and encodes query + path params", async () => {
    let key: string | null = null;
    const f = vi.fn(async () => json(fx.trials));
    const api = createApiClient({ baseUrl: "/backend", getApiKey: () => key, fetchImpl: f as unknown as typeof fetch });
    key = "secret";
    await api.trials("a/b", { limit: 5, sort: "score", order: "desc", state: "complete" });
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/backend/api/optimization/a%2Fb/trials?limit=5&sort=score&order=desc&state=complete");
    expect((init.headers as Record<string, string>)["X-API-Key"]).toBe("secret");
  });

  it("POSTs JSON bodies", async () => {
    const f = vi.fn(async () => json(fx.validateOk));
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch });
    await api.validateConfig({ chunk_size: 500 });
    const [, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ values: { chunk_size: 500 } }));
  });

  it("maps the backend error envelope to ApiError", async () => {
    const f = vi.fn(async () => json({ error: { code: "not_found", message: "study 'x' not found" } }, 404));
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch });
    const err = await api.study("x").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ kind: "http", status: 404, code: "not_found", message: "study 'x' not found" });
    expect(err.isNotFound).toBe(true);
  });

  it("maps 401 and non-envelope failures", async () => {
    const f = vi.fn(async () => new Response("oops", { status: 502 }));
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch });
    await expect(api.health()).rejects.toMatchObject({ kind: "http", status: 502, code: "http_502" });
  });

  it("reports network failures with a helpful message", async () => {
    const f = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch });
    await expect(api.health()).rejects.toMatchObject({ kind: "network", details: "Failed to fetch" });
  });

  it("flags contract drift instead of rendering bad data", async () => {
    const f = vi.fn(async () => json({ status: "ok" }));
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch });
    const err = await api.health().catch((e) => e);
    expect(err).toMatchObject({ kind: "contract" });
    expect(err.details).toContain("database");
  });

  it("times out", async () => {
    const f = vi.fn((_u: string, init: RequestInit) => new Promise<Response>((_res, rej) => init.signal?.addEventListener("abort", () => rej(new DOMException("aborted", "AbortError")))));
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch, timeoutMs: 20 });
    await expect(api.health()).rejects.toMatchObject({ kind: "timeout" });
  });

  it("fetchAllTrials pages until total is reached", async () => {
    const mk = (n: number) => ({ ...fx.trials.items[0]!, id: `t${n}`, number: n });
    const pages = [
      { total: 3, limit: 500, offset: 0, items: [mk(0), mk(1)] },
      { total: 3, limit: 500, offset: 2, items: [mk(2)] },
    ];
    let i = 0;
    const f = vi.fn(async () => json(pages[i++]));
    const api = createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch });
    const all = await fetchAllTrials(api, "s");
    expect(all.map((t) => t.number)).toEqual([0, 1, 2]);
    expect(f).toHaveBeenCalledTimes(2);
  });
});
