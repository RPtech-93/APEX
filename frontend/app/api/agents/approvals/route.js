import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

// Actions agents proposed (emails, tickets). Who sees what is decided by the backend.
export async function GET(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ approvals: [] }, { status: 401 });
  const status = new URL(request.url).searchParams.get("status") || "";
  try {
    const res = await fetch(`${BACKEND}/agents/approvals${status ? `?status=${encodeURIComponent(status)}` : ""}`, {
      headers: { "X-User-Email": session.user.email }, cache: "no-store",
    });
    const data = await res.json().catch(() => ({ approvals: [] }));
    return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ approvals: [], error: "Backend unreachable" }, { status: 502 });
  }
}
