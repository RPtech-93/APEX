import { getToken } from "next-auth/jwt";
import { NextResponse } from "next/server";
import { canViewRequestLogs } from "./lib/requestLogViewers";
import { canUseUtilities } from "./lib/utilityViewers";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";
// [page path, access id]
const GATED_PAGES = [
  ["/dashboard/sales", "sales"],
  ["/dashboard/my-files", "my-files"],
  ["/dashboard/invoice-extractor", "pdf-extractor"],
  ["/dashboard/po-tracker", "inventory-hub"],
];
const ADMIN_ROLES = new Set(["admin", "developer", "tester"]);

export async function middleware(request) {
  const { pathname } = request.nextUrl;

  // Pages given per user from Admin → All Users → Access (backend services/page_access.py).
  // The backend decides; its APIs are guarded too, this only keeps the page itself from opening.
  const gated = GATED_PAGES.find(([prefix]) => pathname === prefix || pathname.startsWith(prefix + "/"));
  if (gated) {
    const token = await getToken({ req: request, secret: process.env.NEXTAUTH_SECRET || "apex-secret-key-change-in-production" });
    if (!token?.email) {
      return NextResponse.redirect(new URL("/", request.url));
    }
    let allowed = false;
    try {
      const res = await fetch(`${BACKEND}/access/check?page=${encodeURIComponent(gated[1])}`,
                              { headers: { "X-User-Email": token.email }, cache: "no-store" });
      allowed = res.ok && (await res.json()).allowed === true;
    } catch { allowed = false; }
    if (!allowed) {
      return NextResponse.redirect(new URL(`/dashboard?access=denied&page=${encodeURIComponent(gated[1])}`, request.url));
    }
  }

  // Protect the admin (access-request approval) dashboard page — the /api/admin/*
  // route itself re-checks role server-side too, this just avoids flashing the
  // page's contents to a non-admin before the client-side check redirects.
  if (pathname.startsWith("/dashboard/admin")) {
    const token = await getToken({ req: request, secret: process.env.NEXTAUTH_SECRET || "apex-secret-key-change-in-production" });
    if (!token) {
      return NextResponse.redirect(new URL("/", request.url));
    }
    if (token.role && !ADMIN_ROLES.has(token.role)) {
      return NextResponse.redirect(new URL("/dashboard?access=denied", request.url));
    }
  }

  // Request logs (which DGX served each request) — only the people in lib/requestLogViewers.js.
  if (pathname.startsWith("/dashboard/request-logs")) {
    const token = await getToken({ req: request, secret: process.env.NEXTAUTH_SECRET || "apex-secret-key-change-in-production" });
    if (!token) {
      return NextResponse.redirect(new URL("/", request.url));
    }
    if (!canViewRequestLogs(token.email)) {
      return NextResponse.redirect(new URL("/dashboard?access=denied", request.url));
    }
  }

  // Utilities (Parquet Converter) — only the people in lib/utilityViewers.js.
  if (pathname.startsWith("/dashboard/parquet-converter")) {
    const token = await getToken({ req: request, secret: process.env.NEXTAUTH_SECRET || "apex-secret-key-change-in-production" });
    if (!token) {
      return NextResponse.redirect(new URL("/", request.url));
    }
    if (!canUseUtilities(token.email)) {
      return NextResponse.redirect(new URL("/dashboard?access=denied", request.url));
    }
  }

  // Paths next.config.mjs rewrites straight to the Flask backend. The backend trusts X-User-Email from
  // localhost, and every rewritten request arrives from localhost — so a header the browser sent is
  // dropped and replaced with the logged-in user's email from the NextAuth session. Every rewritten path
  // gets it: My Files / chat / Projects downloads (/api/filehub/<id>/download, /api/projects/...) need it,
  // and usage is credited to the right person (backend services/usage_log.py).
  if (PROXIED.some((p) => pathname.startsWith(p)) && !pathname.startsWith("/api/auth")) {
    const headers = new Headers(request.headers);
    headers.delete("x-user-email");
    headers.delete("x-user-role");
    const token = await getToken({ req: request, secret: process.env.NEXTAUTH_SECRET || "apex-secret-key-change-in-production" });
    if (token?.email) headers.set("X-User-Email", token.email);
    return NextResponse.next({ request: { headers } });
  }

  return NextResponse.next();
}

const PROXIED = ["/pdf-extractor/", "/po-tracker/", "/parquet/", "/auth/", "/sales/", "/admin/", "/sap/", "/api/", "/recon-api/"];

export const config = {
  matcher: ["/dashboard/sales/:path*", "/dashboard/my-files/:path*", "/dashboard/invoice-extractor/:path*",
            "/dashboard/po-tracker/:path*", "/api/sales/:path*", "/dashboard/admin/:path*", "/dashboard/request-logs/:path*", "/dashboard/parquet-converter/:path*",
            "/pdf-extractor/:path*", "/po-tracker/:path*", "/parquet/:path*", "/auth/:path*", "/sales/:path*",
            "/admin/:path*", "/sap/:path*", "/api/:path*", "/recon-api/:path*"],
};
