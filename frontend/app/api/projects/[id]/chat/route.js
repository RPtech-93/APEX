import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";
import { longTimeoutAgent } from "@/lib/backendAgent";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request, { params }) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  const { id } = await params;
  const body = await request.json().catch(() => ({}));

  try {
    const ctrl = new AbortController();
    // User pressed Stop / closed the tab -> abort the backend call too, so Flask
    // (and through it Ollama) stops generating instead of finishing for nobody.
    request.signal?.addEventListener("abort", () => ctrl.abort(), { once: true });
    const backendRes = await fetch(`${BACKEND}/projects/${id}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Email": session.user.email },
      body: JSON.stringify(body),
      signal: ctrl.signal,
      dispatcher: longTimeoutAgent,
    });

    if (!backendRes.ok) {
      const data = await backendRes.json().catch(() => ({ error: "Backend error" }));
      return Response.json(data, { status: backendRes.status });
    }

    return new Response(backendRes.body, {
      status: backendRes.status,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
      },
    });
  } catch {
    return new Response(
      'data: {"error":"AI service unavailable. Please try again."}\n\n',
      { status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } }
    );
  }
}
