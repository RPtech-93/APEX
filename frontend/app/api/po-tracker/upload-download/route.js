import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export async function POST(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) {
    return new Response(JSON.stringify({ error: "Unauthorized" }), { status: 401 });
  }

  const formData = await request.formData();
  const res = await fetch(`${BACKEND}/po-tracker/upload-download`, {
    method: "POST",
    headers: { "X-User-Email": session.user.email },
    body: formData,
  });

  if (!res.ok) {
    const text = await res.text();
    return new Response(text, { status: res.status, headers: { "Content-Type": "application/json" } });
  }

  const blob = await res.arrayBuffer();
  const contentDisposition = res.headers.get("content-disposition") || "";
  return new Response(blob, {
    status: 200,
    headers: {
      "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "Content-Disposition": contentDisposition,
    },
  });
}
