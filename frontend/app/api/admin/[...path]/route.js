import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";
const ADMIN_ROLES = new Set(["admin", "developer", "tester"]);

// Proxies /api/admin/* -> Flask's /admin/* blueprint. NextAuth is the real
// auth system (Flask never gets a session cookie from that login flow), so
// this route does the auth + role check itself via getServerSession(), then
// forwards trusted identity headers to Flask (only honored from loopback —
// see rbac_decorators.py::current_identity, same bridge assistant.py/file_hub.py use).
async function proxy(request, ctx, method) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  const role = session.user.role || "employee";
  if (!ADMIN_ROLES.has(role)) {
    return Response.json({ error: "Admin access required" }, { status: 403 });
  }

  const { path } = await ctx.params;
  const search = request.nextUrl?.search || "";
  const target = `${BACKEND}/admin/${(path || []).join("/")}${search}`;

  const init = {
    method,
    headers: {
      "X-User-Email": session.user.email,
      "X-User-Role": role,
    },
    cache: "no-store",
  };
  if (method === "POST" || method === "PUT") {
    const body = await request.text();
    if (body) {
      init.body = body;
      init.headers["Content-Type"] = "application/json";
    }
  }

  const res = await fetch(target, init);
  const data = await res.json().catch(() => ({ error: "Backend error" }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}

export async function GET(request, ctx) { return proxy(request, ctx, "GET"); }
export async function POST(request, ctx) { return proxy(request, ctx, "POST"); }
export async function DELETE(request, ctx) { return proxy(request, ctx, "DELETE"); }
