import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function GET() {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }

  const role = session.user.role || "employee";

  const res = await fetch(`${BACKEND}/sales/cells`, {
    headers: {
      "X-User-Email":       session.user.email,
      "X-User-Role":        role,
      "X-User-Brands":      JSON.stringify(session.user.brands || []),
      "X-User-Designation": session.user.designation || "",
    },
    cache: "no-store",
  });
  const data = await res.json().catch(() => ({}));
  return Response.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } });
}
