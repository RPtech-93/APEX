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
    // INACTIVITY timeout, not a flat wall-clock one — see stream-file/route.js
    // for the full rationale. Resets on every chunk received from the
    // backend so a long-but-progressing response (e.g. large document
    // context, long conversation history) isn't cut off by a fixed deadline.
    const INACTIVITY_LIMIT_MS = 1500000;
    let inactivityTimer = setTimeout(() => ctrl.abort(), INACTIVITY_LIMIT_MS);
    const resetInactivityTimer = () => {
      clearTimeout(inactivityTimer);
      inactivityTimer = setTimeout(() => ctrl.abort(), INACTIVITY_LIMIT_MS);
    };

    const backendRes = await fetch(`${BACKEND}/assistant/stream`, {
      method: "POST",
      headers: {
        "Content-Type":       "application/json",
        "X-User-Email":       session.user.email,
        "X-User-Role":        session.user.role || "employee",
        "X-User-Brands":      JSON.stringify(session.user.brands || []),
        "X-User-Designation": session.user.designation || "",
      },
      body: JSON.stringify(body),
      signal: ctrl.signal,
      dispatcher: longTimeoutAgent,
    });
    resetInactivityTimer();

    if (!backendRes.body) {
      clearTimeout(inactivityTimer);
      return new Response(backendRes.body, {
        status: backendRes.status,
        headers: {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
          "X-Accel-Buffering": "no",
        },
      });
    }

    const reader = backendRes.body.getReader();
    let closed = false;
    const stream = new ReadableStream({
      async pull(controller) {
        if (closed) return;
        try {
          const { done, value } = await reader.read();
          if (done) {
            closed = true;
            clearTimeout(inactivityTimer);
            try { controller.close(); } catch {}
            return;
          }
          resetInactivityTimer();
          controller.enqueue(value);
        } catch (err) {
          if (closed) return;
          closed = true;
          clearTimeout(inactivityTimer);
          try { controller.error(err); } catch {}
        }
      },
      cancel(reason) {
        closed = true;
        clearTimeout(inactivityTimer);
        reader.cancel(reason).catch(() => {});
      },
    });

    return new Response(stream, {
      status: backendRes.status,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
      },
    });
  } catch (err) {
    const msg = err?.name === "AbortError"
      ? "The server went silent for too long and the request was stopped. Try a shorter message or try again."
      : "AI service unavailable. Please try again.";
    return new Response(
      `data: ${JSON.stringify({ error: msg })}\n\n`,
      { status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } }
    );
  }
}
