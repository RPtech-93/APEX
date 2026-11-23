import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request, { params }) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  const { id } = await params;
  const body = await request.json().catch(() => ({}));
  const res = await fetch(`${BACKEND}/projects/${id}/save-chat`, {
    cache: "no-store",
    method: "POST",
    headers: { "Content-Type": "application/json", "X-User-Email": session.user.email },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({ error: "Backend error" }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}
