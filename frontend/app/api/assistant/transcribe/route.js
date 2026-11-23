import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  const contentType = request.headers.get("content-type") || "";
  const res = await fetch(`${BACKEND}/assistant/transcribe`, {
    method: "POST",
    headers: {
      "Content-Type": contentType,
      "X-User-Email": session.user.email,
    },
    body: request.body,
    // @ts-ignore
    duplex: "half",
  });
  const data = await res.json().catch(() => ({ error: "Transcription failed." }));
  return Response.json(data, { status: res.status });
}
