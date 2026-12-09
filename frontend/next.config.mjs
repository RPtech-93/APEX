// Flask backend for the rewrites below; the API routes read the same variable.
const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

/** @type {import('next').NextConfig} */
const nextConfig = {
  devIndicators: false,
  allowedDevOrigins: ['192.168.10.54'],
  async rewrites() {
    return {
      beforeFiles: [
        { source: "/api/auth/:path*", destination: "/api/auth/:path*" },
      ],
      afterFiles: [
        { source: "/pdf-extractor/:path*", destination: `${BACKEND}/pdf-extractor/:path*` },
        { source: "/po-tracker/:path*", destination: `${BACKEND}/po-tracker/:path*` },
        { source: "/parquet/:path*", destination: `${BACKEND}/parquet/:path*` },
        { source: "/auth/:path*", destination: `${BACKEND}/auth/:path*` },
        { source: "/sales/:path*", destination: `${BACKEND}/sales/:path*` },
        { source: "/admin/:path*", destination: `${BACKEND}/admin/:path*` },
        { source: "/sap/:path*", destination: `${BACKEND}/sap/:path*` },
        // BOS Agent report links -> backend (login + agent access check, then Recon API with its key).
        // ONLY this path: the Recon API is never exposed directly (2026-11-26).
        { source: "/recon-api/recons/:id/report", destination: `${BACKEND}/agents/recon/reports/:id` },
      ],
      // Only proxy /api/* to the backend if no Next.js API route (including
      // dynamic ones like /api/projects/[id]) already handled the request —
      // otherwise this catch-all shadows our own session-authenticated routes.
      fallback: [
        { source: "/api/:path*", destination: `${BACKEND}/:path*` },
      ],
    };
  },
  httpAgentOptions: { keepAlive: true },
  // PDF Extractor now runs OCR (up to 300s) then a 72B-model extraction call
  // (up to 600s) sequentially in one request — worst case ~900s. Needs
  // headroom above that and below gunicorn's own --timeout 1800.
  // Next 16 silently truncates proxied request bodies over 10MB by default,
  // so PDF Extractor uploads of larger PDFs never reached the backend and
  // the upload just hung. Raise the limit for the rewrite proxy.
  experimental: { proxyTimeout: 1200000, proxyClientMaxBodySize: "200mb" },
};
export default nextConfig;
