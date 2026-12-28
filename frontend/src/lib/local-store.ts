import { useSyncExternalStore } from "react";
import type { z } from "zod";
import "./zod-config";

/**
 * Tiny validated persistent store on top of Web Storage, exposed through useSyncExternalStore.
 * Snapshots are cached by raw string so React sees a stable reference between changes.
 */
export interface LocalStore<T> {
  get(): T;
  set(value: T): void;
  subscribe(cb: () => void): () => void;
  /** React hook; `serverValue` is what SSR / first hydration render sees. */
  use(): T;
}

export function createLocalStore<T>(opts: {
  key: string;
  schema: z.ZodType<T>;
  fallback: T;
  storage?: () => Storage | undefined;
}): LocalStore<T> {
  const storage = opts.storage ?? (() => (typeof window === "undefined" ? undefined : window.localStorage));
  const listeners = new Set<() => void>();
  let cachedRaw: string | null | undefined;
  let cachedValue: T = opts.fallback;

  function read(): T {
    let raw: string | null = null;
    try {
      raw = storage()?.getItem(opts.key) ?? null;
    } catch {
      raw = null;
    }
    if (raw === cachedRaw) return cachedValue;
    cachedRaw = raw;
    if (raw === null) {
      cachedValue = opts.fallback;
    } else {
      try {
        const parsed = opts.schema.safeParse(JSON.parse(raw));
        cachedValue = parsed.success ? parsed.data : opts.fallback;
      } catch {
        cachedValue = opts.fallback;
      }
    }
    return cachedValue;
  }

  function emit() {
    listeners.forEach((l) => l());
  }

  const store: LocalStore<T> = {
    get: read,
    set(value) {
      try {
        storage()?.setItem(opts.key, JSON.stringify(value));
      } catch {
        /* storage full / disabled: keep in-memory behaviour only */
      }
      emit();
    },
    subscribe(cb) {
      listeners.add(cb);
      const onStorage = (e: StorageEvent) => {
        if (e.key === opts.key || e.key === null) cb();
      };
      if (typeof window !== "undefined") window.addEventListener("storage", onStorage);
      return () => {
        listeners.delete(cb);
        if (typeof window !== "undefined") window.removeEventListener("storage", onStorage);
      };
    },
    use() {
      return useSyncExternalStore(store.subscribe, store.get, () => opts.fallback);
    },
  };
  return store;
}
