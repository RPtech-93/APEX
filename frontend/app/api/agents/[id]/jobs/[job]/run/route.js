import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

// "Run now" for an agent's scheduled job (admins; the backend checks).
export async function POST(request, { params }) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  const { id, job } = await params;
  try {
    const res = await fetch(`${BACKEND}/agents/${encodeURIComponent(id)}/jobs/${encodeURIComponent(job)}/run`, {
      method: "POST", headers: { "X-User-Email": session.user.email }, cache: "no-store",
    });
    const data = await res.json().catch(() => ({ error: "Backend error" }));
    return Response.json(data, { status: res.status });
  } catch {
    return Response.json({ error: "Backend unreachable" }, { status: 502 });
  }
}
