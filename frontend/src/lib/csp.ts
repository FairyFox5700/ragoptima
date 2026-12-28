import { apiOrigin } from "./config";

/** Strict, nonce-based Content-Security-Policy. Built per request in `src/proxy.ts`. */
export function buildCsp(opts: { nonce: string; isDev: boolean; apiBase: string }): string {
  const origin = apiOrigin(opts.apiBase);
  const connect = ["'self'", origin, opts.isDev ? "ws:" : null].filter(Boolean).join(" ");
  const directives = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${opts.nonce}' 'strict-dynamic'${opts.isDev ? " 'unsafe-eval'" : ""}`,
    // Dev needs inline styles for HMR overlays; production only allows our stylesheet + nonce'd tags.
    `style-src 'self' ${opts.isDev ? "'unsafe-inline'" : `'nonce-${opts.nonce}'`}`,
    "img-src 'self' data: blob:",
    "font-src 'self'",
    `connect-src ${connect}`,
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ];
  return directives.join("; ");
}
