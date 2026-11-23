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

  const contentType = request.headers.get("content-type") || "";

  try {
    const ctrl = new AbortController();
    // User pressed Stop / closed the tab -> abort the backend call too, so Flask
    // (and through it Ollama) stops generating instead of finishing for nobody.
    request.signal?.addEventListener("abort", () => ctrl.abort(), { once: true });
    // INACTIVITY timeout, not a flat wall-clock one: reset every time a chunk
    // actually arrives from the backend. A large multi-file batch (e.g. 30+
    // PDFs run through OCR + per-file summarization + a final combine step)
    // can legitimately take well over 25 minutes total while still sending
    // periodic "Reading X..." / "Summarizing file N/M..." progress events the
    // whole time -- a fixed 25-minute deadline was cutting those off midprogress even though the backend was still actively working. This only
    // aborts if the backend goes fully silent for 25 minutes straight.
    const INACTIVITY_LIMIT_MS = 1500000;
    let inactivityTimer = setTimeout(() => ctrl.abort(), INACTIVITY_LIMIT_MS);
    const resetInactivityTimer = () => {
      clearTimeout(inactivityTimer);
      inactivityTimer = setTimeout(() => ctrl.abort(), INACTIVITY_LIMIT_MS);
    };

    const backendRes = await fetch(`${BACKEND}/assistant/stream-file`, {
      method: "POST",
      headers: {
        "Content-Type": contentType,
        "X-User-Email": session.user.email,
      },
      body: request.body,
      // @ts-ignore — duplex needed for streaming body in Node.js fetch
      duplex: "half",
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

    // Re-wrap the backend's stream so every chunk received resets the
    // inactivity timer, instead of a single flat deadline covering the
    // whole request regardless of ongoing progress.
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
      ? "The server went silent for too long and the request was stopped. If you uploaded many files, try again — large batches can take a while."
      : "AI service unavailable. Please try again.";
    return new Response(
      `data: ${JSON.stringify({ error: msg })}\n\n`,
      { status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } }
    );
  }
}
