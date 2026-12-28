/** Build-time API base URL. Must use the literal `process.env.NEXT_PUBLIC_API_URL` so Next inlines it. */
export const DEFAULT_API_URL = "http://127.0.0.1:8000";

export function normalizeBaseUrl(raw: string | undefined): string {
  const v = (raw ?? "").trim();
  return (v === "" ? DEFAULT_API_URL : v).replace(/\/+$/, "");
}

export const API_URL = normalizeBaseUrl(process.env.NEXT_PUBLIC_API_URL);

/** The origin the CSP must allow in `connect-src`; null for same-origin (relative) base URLs. */
export function apiOrigin(base: string): string | null {
  if (!/^https?:\/\//i.test(base)) return null;
  try {
    return new URL(base).origin;
  } catch {
    return null;
  }
}
