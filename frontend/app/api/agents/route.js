import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

// Agents this user may use. The backend decides from rbac.db (role + team).
export async function GET() {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ agents: [] }, { status: 401 });
  try {
    const res = await fetch(`${BACKEND}/agents`, { headers: { "X-User-Email": session.user.email }, cache: "no-store" });
    const data = await res.json().catch(() => ({ agents: [] }));
    return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ agents: [] }, { status: 502, headers: { "Cache-Control": "no-store" } });
  }
}
