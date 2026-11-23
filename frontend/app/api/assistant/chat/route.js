import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";
import { longTimeoutAgent } from "@/lib/backendAgent";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }

  const contentType = request.headers.get("content-type") || "";

  // File upload — stream raw body directly so multipart boundary is preserved
  if (contentType.includes("multipart/form-data")) {
    const res = await fetch(`${BACKEND}/assistant/chat-with-file`, {
      cache: "no-store",
      method: "POST",
      headers: {
        "Content-Type": contentType,
        "X-User-Email": session.user.email,
      },
      body: request.body,
      // @ts-ignore — duplex needed for streaming body in Node.js fetch
      duplex: "half",
      dispatcher: longTimeoutAgent,
    });
    const data = await res.json().catch(() => ({ error: "Backend error." }));
    return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
  }

  // Plain JSON
  const body = await request.json().catch(() => ({}));
  const res = await fetch(`${BACKEND}/assistant/chat`, {
    cache: "no-store",
    method: "POST",
    headers: {
      "Content-Type":       "application/json",
      "X-User-Email":       session.user.email,
      "X-User-Role":        session.user.role || "employee",
      "X-User-Brands":      JSON.stringify(session.user.brands || []),
      "X-User-Designation": session.user.designation || "",
    },
    body: JSON.stringify(body),
    dispatcher: longTimeoutAgent,
  });
  const data = await res.json().catch(() => ({ error: "Backend error." }));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}
