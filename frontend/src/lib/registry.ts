import type { Parameter, ParamValue } from "@/lib/api/schemas";

/** Mirrors ConfigurationRegistry.is_active: a parameter is active only when every dependency matches. */
export function isActive(param: Parameter, values: Readonly<Record<string, ParamValue>>, all: readonly Parameter[]): boolean {
  return Object.entries(param.depends_on).every(([dep, allowed]) => {
    const current = values[dep] ?? all.find((p) => p.id === dep)?.default;
    return current !== undefined && allowed.includes(current);
  });
}

export function defaultsOf(params: readonly Parameter[]): Record<string, ParamValue> {
  return Object.fromEntries(params.map((p) => [p.id, p.default]));
}

/** Parameters whose value differs from the baseline/default values. */
export function changedKeys(a: Readonly<Record<string, ParamValue>>, b: Readonly<Record<string, ParamValue>>): string[] {
  return [...new Set([...Object.keys(a), ...Object.keys(b)])].filter((k) => a[k] !== b[k]).sort();
}
