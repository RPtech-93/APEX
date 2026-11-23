import { getServerSession } from "next-auth/next";
import { authOptions } from "@/app/api/auth/[...nextauth]/route";
import { createHash } from "crypto";
import { promises as fs } from "fs";
import path from "path";

// One small JSON file per user (named by a hash of their email), so prod (:3000)
// and dev (:3001) — which share this folder — never race on a shared file.
const STORE = process.env.AVATAR_STORE || path.join(process.cwd(), "..", "backend", "data", "avatars");

const ENUMS = {
  type: ["person", "planet", "initials"],
  gender: ["male", "female", "other"],
  hair: ["short", "sidepart", "spiky", "buzz", "curly", "turban", "bald", "long", "bob", "ponytail", "bun", "braid", "afro", "hijab"],
  hairColor: ["black", "darkbrown", "brown", "auburn", "blonde", "grey", "white", "emerald", "blue", "pink", "purple"],
  facialHair: ["none", "stubble", "mustache", "goatee", "full"],
  glasses: ["none", "round", "square", "shades"],
};
const HEX = /^#[0-9a-fA-F]{6}$/;

function clean(a) {
  if (!a || typeof a !== "object") return null;
  const out = {};
  for (const [k, allowed] of Object.entries(ENUMS)) {
    if (a[k] !== undefined) {
      if (!allowed.includes(a[k])) return null;
      out[k] = a[k];
    }
  }
  if (!out.type) return null;
  if (a.skin !== undefined) {
    if (!Number.isInteger(a.skin) || a.skin < 0 || a.skin > 5) return null;
    out.skin = a.skin;
  }
  for (const k of ["bg", "outfit"]) {
    if (a[k] !== undefined) {
      if (typeof a[k] !== "string" || !HEX.test(a[k])) return null;
      out[k] = a[k];
    }
  }
  return out;
}

function fileFor(email) {
  return path.join(STORE, createHash("sha256").update(email.toLowerCase()).digest("hex").slice(0, 32) + ".json");
}

export async function GET() {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  try {
    const avatar = JSON.parse(await fs.readFile(fileFor(session.user.email), "utf8"));
    return Response.json({ avatar }, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ avatar: null }, { headers: { "Cache-Control": "no-store" } });
  }
}

export async function POST(request) {
  const session = await getServerSession(authOptions);
  if (!session?.user?.email) return Response.json({ error: "Unauthorized" }, { status: 401 });
  const body = await request.json().catch(() => ({}));
  const avatar = clean(body.avatar);
  if (!avatar) return Response.json({ error: "Invalid avatar" }, { status: 400 });
  await fs.mkdir(STORE, { recursive: true });
  const target = fileFor(session.user.email);
  const tmp = `${target}.${process.pid}.tmp`;
  await fs.writeFile(tmp, JSON.stringify(avatar));
  await fs.rename(tmp, target);
  return Response.json({ avatar }, { headers: { "Cache-Control": "no-store" } });
}
