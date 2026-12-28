import { describe, expect, it, vi } from "vitest";
import { forgetStudy, rememberStudy, studiesStore, demoStore } from "./stores";

describe("local stores", () => {
  it("remembers studies newest-first, de-duplicated, and notifies subscribers", () => {
    const cb = vi.fn();
    const off = studiesStore.subscribe(cb);
    rememberStudy({ id: "a", name: "A" });
    rememberStudy({ id: "b", name: "B", algorithm: "tpe" });
    rememberStudy({ id: "a", name: "A2" });
    expect(studiesStore.get().map((s) => s.id)).toEqual(["a", "b"]);
    expect(studiesStore.get()[0]!.name).toBe("A2");
    expect(cb).toHaveBeenCalled();
    forgetStudy("a");
    expect(studiesStore.get().map((s) => s.id)).toEqual(["b"]);
    off();
  });
  it("snapshots are referentially stable between changes (useSyncExternalStore requirement)", () => {
    rememberStudy({ id: "z", name: "Z" });
    expect(studiesStore.get()).toBe(studiesStore.get());
  });
  it("corrupt storage falls back instead of throwing", () => {
    window.localStorage.setItem("ragoptima.demo.v1", "{not json");
    expect(demoStore.get()).toBe(false);
    window.localStorage.setItem("ragoptima.studies.v1", JSON.stringify([{ nope: 1 }]));
    expect(studiesStore.get()).toEqual([]);
  });
});
