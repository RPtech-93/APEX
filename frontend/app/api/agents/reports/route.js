import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

// Results of scheduled / event agent jobs, for the agents this user may use.
export async function GET() {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ reports: [] }, { status: 401 });
  try {
    const res = await fetch(`${BACKEND}/agents/reports`, { headers: { "X-User-Email": session.user.email }, cache: "no-store" });
    const data = await res.json().catch(() => ({ reports: [] }));
    return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ reports: [], error: "Backend unreachable" }, { status: 502 });
  }
}
