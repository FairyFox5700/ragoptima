"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { rememberStudy } from "@/lib/stores";
import { useApi } from "./context";
import type { ApiClient } from "./client";
import { isApiError, type ApiError } from "./errors";
import type { OptimizationResult, StartRequest } from "./schemas";

/**
 * Live optimization run.
 *
 * `POST /api/optimization/start` is synchronous: it only returns the study id when the study is
 * finished, and the backend has no progress/stream endpoint. To still show *real* live progress we
 * (1) remember which study ids already own a baseline evaluation, (2) start the request, and
 * (3) poll `GET /api/evaluations?kind=baseline` until a new study id appears. That id is then
 * polled through `GET /api/optimization/{id}` and `/trials`. The backend serialises
 * optimizations with a lock, so "the new study id" is unambiguous while one run is in flight.
 */
export type RunPhase = "idle" | "running" | "done" | "error";

export interface RunState {
  phase: RunPhase;
  request: StartRequest | null;
  startedAt: number | null;
  studyId: string | null;
  result: OptimizationResult | null;
  error: ApiError | Error | null;
}

interface RunApi extends RunState {
  start(request: StartRequest): void;
  reset(): void;
}

const Ctx = createContext<RunApi | null>(null);
const IDLE: RunState = { phase: "idle", request: null, startedAt: null, studyId: null, result: null, error: null };
const PAGE = 200;

export async function baselineStudyIds(api: ApiClient): Promise<Set<string>> {
  const head = await api.evaluations({ kind: "baseline", limit: 1 });
  const offset = Math.max(0, head.total - PAGE);
  const page = await api.evaluations({ kind: "baseline", limit: PAGE, offset });
  return new Set(page.items.map((e) => e.study_id).filter((x): x is string => !!x));
}

export function RunProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const qc = useQueryClient();
  const [state, setState] = useState<RunState>(IDLE);
  const known = useRef<Set<string>>(new Set());

  const mutation = useMutation({
    mutationFn: (req: StartRequest) => api.startOptimization(req),
  });
  const { mutate, reset: resetMutation } = mutation;

  const start = useCallback(
    (request: StartRequest) => {
      setState({ ...IDLE, phase: "running", request, startedAt: Date.now() });
      void (async () => {
        try {
          known.current = await baselineStudyIds(api);
        } catch {
          known.current = new Set(); // discovery is best-effort; the run itself must not depend on it
        }
        mutate(request, {
          onSuccess: (result) => {
            rememberStudy({ id: result.study_id, name: request.name, algorithm: request.algorithm });
            setState((s) => ({ ...s, phase: "done", studyId: result.study_id, result }));
            void qc.invalidateQueries({ queryKey: ["study", result.study_id] });
            void qc.invalidateQueries({ queryKey: ["trials", result.study_id] });
            void qc.invalidateQueries({ queryKey: ["evaluations"] });
          },
          onError: (error) => {
            setState((s) => ({ ...s, phase: "error", error: isApiError(error) ? error : (error as Error) }));
          },
        });
      })();
    },
    [api, mutate, qc],
  );

  const reset = useCallback(() => {
    resetMutation();
    setState(IDLE);
  }, [resetMutation]);

  // Discover the study id of the in-flight run.
  useEffect(() => {
    if (state.phase !== "running" || state.studyId) return;
    let stopped = false;
    const tick = async () => {
      try {
        const ids = await baselineStudyIds(api);
        const fresh = [...ids].find((id) => !known.current.has(id));
        if (fresh && !stopped) {
          rememberStudy({ id: fresh, name: state.request?.name ?? fresh, algorithm: state.request?.algorithm });
          setState((s) => (s.studyId ? s : { ...s, studyId: fresh }));
        }
      } catch {
        /* transient: the next tick retries */
      }
    };
    const timer = setInterval(() => void tick(), 1000);
    void tick();
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [api, state.phase, state.studyId, state.request]);

  const value = useMemo<RunApi>(() => ({ ...state, start, reset }), [state, start, reset]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useRun(): RunApi {
  const c = useContext(Ctx);
  if (!c) throw new Error("useRun must be used inside <RunProvider>");
  return c;
}
