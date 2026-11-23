// What orbits Apex: every feature page plus the team agents this user can see.
// ring: 0 = chats, 1 = tools, 2 = agents + account (used for ordering and by the CSS fallback).
// Each planet's colour (and its page's) comes from lib/planetThemes.js.
import { PLANET_HUES, agentHue } from "@/lib/planetThemes";
import { canOpen } from "@/lib/pageAccess";

export const SALES_ROLES = new Set(["admin", "manager", "sales", "sales_manager", "MD", "developer", "tester"]);
export const ADMIN_ROLES = new Set(["admin", "developer", "tester"]);

export const BASE_PLANETS = [
  { id: "general", ring: 0, label: "General Chat", sub: "Ask anything — ideas, drafts, maths", icon: "✦", path: "/dashboard", big: true },
  { id: "sap", ring: 0, label: "SAP Chat", sub: "Live SAP HANA — sales, branches, products", icon: "◎", path: "/dashboard/sap-chat" },
  { id: "write", ring: 0, label: "Write", sub: "Summaries, emails, rewrites", icon: "⌘", path: "/dashboard/write" },
  { id: "sales", ring: 1, label: "Sales Intelligence", sub: "Sales KPIs and data insights", icon: "📈", path: "/dashboard/sales" },
  { id: "myfiles", ring: 1, label: "My Files", sub: "Personal files · Projects · AI search", icon: "🗂️", path: "/dashboard/my-files" },
  { id: "pdf", ring: 1, label: "PDF Extractor", sub: "AI extraction from any PDF to Excel", icon: "📄", path: "/dashboard/invoice-extractor" },
  { id: "inventory", ring: 1, label: "Inventory Hub", sub: "AutoStock · InventIQ · LiveStock", icon: "📦", path: "/dashboard/po-tracker" },
  { id: "profile", ring: 2, label: "My Profile", sub: "Your avatar, brands and access", icon: "👤", path: "/dashboard/profile" },
  { id: "admin", ring: 2, label: "Admin", sub: "Approve access requests · manage users", icon: "🛡️", path: "/dashboard/admin", roles: ADMIN_ROLES },
];

// access = GET /api/access/me — Sales and the tool pages show only when given (Admin → Access)
export function buildPlanetDefs(agents, role, access) {
  const list = BASE_PLANETS.filter(p => (!p.roles || p.roles.has(role)) && canOpen(access, p.path)).map(p => ({ ...p, hue: PLANET_HUES[p.id] }));
  const agentPlanets = (agents || []).map((a, i) => ({
    id: `agent-${a.id}`, ring: 2, label: a.name, sub: a.description ? a.description.split(".")[0] : "Team agent",
    icon: "🤖", agent: true, hue: agentHue(a.id),
    path: `/dashboard/agents/${encodeURIComponent(a.id)}`,
  }));
  return [...list, ...agentPlanets];
}
