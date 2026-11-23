import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function GET() {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json([], { status: 401 });
  }
  const res = await fetch(`${BACKEND}/po-tracker/brands`, {
    headers: { "X-User-Email": session.user.email },
    cache: "no-store",
  });
  const data = await res.json().catch(() => []);
  return Response.json(data, { headers: { "Cache-Control": "no-store" } });
}
