import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function GET() {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ models: [] }, { status: 401 });
  }
  try {
    const res = await fetch(`${BACKEND}/assistant/models`, { headers: { "X-User-Email": session.user.email }, cache: "no-store" });
    const data = await res.json().catch(() => ({ models: [] }));
    return Response.json(data, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ models: [] }, { status: 502, headers: { "Cache-Control": "no-store" } });
  }
}
