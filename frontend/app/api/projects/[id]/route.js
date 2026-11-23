import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function GET(request, { params }) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  const { id } = await params;
  const res = await fetch(`${BACKEND}/projects/${id}`, {
    cache: "no-store",
    headers: { "X-User-Email": session.user.email },
  });
  const data = await res.json().catch(() => ({ error: "Backend error" }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}

export async function DELETE(request, { params }) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  const { id } = await params;
  const res = await fetch(`${BACKEND}/projects/${id}`, {
    cache: "no-store",
    method: "DELETE",
    headers: { "X-User-Email": session.user.email },
  });
  const data = await res.json().catch(() => ({ error: "Backend error" }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}
