import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function GET(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ history: [], count: 0 }, { status: 200 });
  }
  const { searchParams } = new URL(request.url);
  const useCase = searchParams.get("use_case") || "general";
  const res = await fetch(`${BACKEND}/sales/history?use_case=${encodeURIComponent(useCase)}`, {
    cache: "no-store",
    headers: { "X-User-Email": session.user.email },
  });
  const data = await res.json().catch(() => ({ history: [], count: 0 }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}

export async function DELETE(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ cleared: false }, { status: 401 });
  }
  const { searchParams } = new URL(request.url);
  const useCase = searchParams.get("use_case") || "general";
  const res = await fetch(`${BACKEND}/sales/history?use_case=${encodeURIComponent(useCase)}`, {
    cache: "no-store",
    method: "DELETE",
    headers: { "X-User-Email": session.user.email },
  });
  const data = await res.json().catch(() => ({ cleared: true }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}
