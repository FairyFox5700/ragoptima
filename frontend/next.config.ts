import type { NextConfig } from "next";

/**
 * NEXT_PUBLIC_API_URL (build-time) is where the browser sends API calls.
 *  - absolute URL, e.g. https://api.example.com  -> the backend must allow this origin via CORS
 *    (the milestone-1 backend does not ship CORSMiddleware, see docs/FRONTEND.md "API gaps").
 *  - relative path, e.g. /backend                -> same-origin; Next rewrites /backend/* to
 *    API_PROXY_TARGET (server-side env, e.g. http://127.0.0.1:8000). No CORS needed.
 */
const proxyTarget = process.env.API_PROXY_TARGET?.replace(/\/+$/, "");

const nextConfig: NextConfig = {
  // Lets e2e builds (different NEXT_PUBLIC_API_URL) coexist with the production build.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  reactStrictMode: true,
  poweredByHeader: false,
  async rewrites() {
    if (!proxyTarget) return [];
    return [{ source: "/backend/:path*", destination: `${proxyTarget}/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
