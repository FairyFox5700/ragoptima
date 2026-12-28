import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { Providers, makeQueryClient } from "@/components/providers";
import { studiesStore } from "@/lib/stores";
import { DEMO_REQUEST } from "@/lib/demo";
import { fx } from "@/test/fixtures";
import { mockClient } from "@/test/render";
import { baselineStudyIds, useRun } from "./run-context";

const ev = (study_id: string | null, i: number) => ({ ...fx.baselineRun, id: `e${i}`, study_id });

describe("run provider (live optimization)", () => {
  it("baselineStudyIds pages to the newest 200 evaluations and ignores standalone baselines", async () => {
    const evaluations = vi.fn(async (q: { limit?: number; offset?: number }) =>
      q.limit === 1 ? { total: 450, items: [] } : { total: 450, items: [ev(null, 1), ev("s1", 2), ev("s2", 3)] },
    );
    const ids = await baselineStudyIds(mockClient({ evaluations }) as never);
    expect([...ids].sort()).toEqual(["s1", "s2"]);
    expect(evaluations).toHaveBeenLastCalledWith({ kind: "baseline", limit: 200, offset: 250 });
  });

  it("discovers the in-flight study id while the synchronous POST is pending, then completes", async () => {
    let finish!: (v: unknown) => void;
    const start = vi.fn(() => new Promise((res) => { finish = res; }));
    let phase = 0;
    const evaluations = vi.fn(async () => ({ total: 1, items: phase === 0 ? [ev("old", 1)] : [ev("old", 1), ev("fresh-study", 2)] }));
    const client = mockClient({ startOptimization: start, evaluations });
    const wrapper = ({ children }: { children: ReactNode }) => <Providers client={client} queryClient={makeQueryClient({ retry: false })}>{children}</Providers>;
    const { result } = renderHook(() => useRun(), { wrapper });

    act(() => result.current.start(DEMO_REQUEST));
    expect(result.current.phase).toBe("running");
    await waitFor(() => expect(start).toHaveBeenCalled());
    phase = 1;
    await waitFor(() => expect(result.current.studyId).toBe("fresh-study"), { timeout: 4000 });
    expect(studiesStore.get().map((s) => s.id)).toContain("fresh-study");

    await act(async () => finish({ ...fx.start }));
    await waitFor(() => expect(result.current.phase).toBe("done"));
    expect(result.current.studyId).toBe(fx.start.study_id);
    expect(result.current.result?.stop_reason).toBe("max_trials");
  });

  it("surfaces a failed run", async () => {
    const client = mockClient({ startOptimization: vi.fn(async () => { throw new Error("backend exploded"); }) });
    const wrapper = ({ children }: { children: ReactNode }) => <Providers client={client} queryClient={makeQueryClient({ retry: false })}>{children}</Providers>;
    const { result } = renderHook(() => useRun(), { wrapper });
    act(() => result.current.start(DEMO_REQUEST));
    await waitFor(() => expect(result.current.phase).toBe("error"));
    expect(result.current.error?.message).toBe("backend exploded");
    act(() => result.current.reset());
    expect(result.current.phase).toBe("idle");
  });
});
