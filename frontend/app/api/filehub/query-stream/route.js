import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";
import { longTimeoutAgent } from "@/lib/backendAgent";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request) {
  let session;
  try {
    session = await getServerSession(authOptions);
  } catch {
    return new Response(
      'data: {"error":"Session expired. Please sign out and sign in again."}\n\n',
      { status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } }
    );
  }

  if (!session?.user?.email) {
    return new Response(
      'data: {"error":"Session expired. Please sign out and sign in again."}\n\n',
      { status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } }
    );
  }

  const body = await request.json().catch(() => ({}));

  try {
    const ctrl = new AbortController();
    // User pressed Stop / closed the tab -> abort the backend call too, so Flask
    // (and through it Ollama) stops generating instead of finishing for nobody.
    request.signal?.addEventListener("abort", () => ctrl.abort(), { once: true });
    const timer = setTimeout(() => ctrl.abort(), 1500000);
    const backendRes = await fetch(`${BACKEND}/filehub/query-stream`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-User-Email": session.user.email,
      },
      body: JSON.stringify(body),
      signal: ctrl.signal,
      dispatcher: longTimeoutAgent,
    });
    clearTimeout(timer);

    return new Response(backendRes.body, {
      status: backendRes.status,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
      },
    });
  } catch (err) {
    const msg = err?.name === "AbortError"
      ? "Request timed out. Try a shorter message."
      : "AI service unavailable. Please try again.";
    return new Response(
      `data: ${JSON.stringify({ error: msg })}\n\n`,
      { status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } }
    );
  }
}
