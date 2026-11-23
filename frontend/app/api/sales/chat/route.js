import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";
import { longTimeoutAgent } from "@/lib/backendAgent";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  const body = await request.json();
  const res = await fetch(`${BACKEND}/sales/chat`, {
    cache: "no-store",
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-User-Email": session.user.email,
    },
    body: JSON.stringify(body),
    dispatcher: longTimeoutAgent,
  });
  const data = await res.json().catch(() => ({ error: "Backend error." }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}
