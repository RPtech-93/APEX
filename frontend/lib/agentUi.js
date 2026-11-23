// Shared look for team agents (side menu, Agents directory, agent chat header).
// Agents come from GET /api/agents; nothing here decides who may use one.

// Accent per agent, picked from the id so it stays the same everywhere and
// for every user. Emerald is left out — it is the app's own colour.
const ACCENTS = ["#8b5cf6", "#0ea5e9", "#f59e0b", "#f43f5e", "#14b8a6", "#6366f1", "#f97316", "#ec4899"];

export function agentAccent(id = "") {
  let h = 0;
  for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return ACCENTS[h % ACCENTS.length];
}

// "Credit Agent" -> "Credit", "Warehouse (WMS) Agent" -> "Warehouse (WMS)"
export function agentShortName(name = "") {
  return String(name).replace(/\s+agent\b/i, "").trim() || name;
}

// "Credit Agent" -> "C", "Engine Test (admin)" -> "ET"
export function agentInitials(name = "") {
  const words = String(name).replace(/\(.*?\)/g, " ").split(/\s+/)
    .filter(w => w && !/^agent$/i.test(w));
  return (words.slice(0, 2).map(w => w[0]).join("") || "A").toUpperCase();
}

// First sentence of the description, for one-line places.
export function agentTagline(description = "") {
  const s = String(description).trim();
  if (!s) return "Team agent";
  const m = s.match(/^.*?[.!?](\s|$)/);
  return (m ? m[0] : s).trim().replace(/[.!?]$/, "");
}

export function AgentAvatar({ agent, size = 28, radius = 8 }) {
  const c = agentAccent(agent?.id);
  return (
    <span
      aria-hidden="true"
      style={{
        width: size, height: size, borderRadius: radius, flexShrink: 0,
        display: "inline-flex", alignItems: "center", justifyContent: "center",
        background: `${c}26`, border: `1px solid ${c}66`, color: c,
        fontSize: Math.round(size * 0.4), fontWeight: 700, letterSpacing: "-0.02em",
      }}
    >
      {agentInitials(agent?.name)}
    </span>
  );
}

// Small stroke icons (24px grid, drawn at `size`), so the menu has no emoji.
export const PATHS = {
  sparkles: "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15z",
  chart: "M3 3v18h18 M8 17v-5 M13 17V8 M18 17v-8",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5z M14 3v5h5 M9 13h6 M9 17h6",
  boxes: "M3 8l9-5 9 5-9 5-9-5z M3 8v8l9 5 9-5V8 M12 13v8",
  shield: "M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3z M9 12l2 2 4-4",
  check: "M9 11l3 3 8-8 M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9",
  grid: "M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z",
  chevron: "M6 9l6 6 6-6",
  back: "M15 18l-6-6 6-6",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14z M21 21l-4.3-4.3",
  arrow: "M5 12h14 M13 6l6 6-6 6",
  globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M3 12h18 M12 3a14 14 0 0 1 0 18 M12 3a14 14 0 0 0 0 18",
  database: "M12 8c4.4 0 8-1.3 8-3s-3.6-3-8-3-8 1.3-8 3 3.6 3 8 3z M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5 M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  pen: "M12 20h9 M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z",
  user: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2 M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z",
  users: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M22 21v-2a4 4 0 0 0-3-3.9 M16 3.1a4 4 0 0 1 0 7.8",
  building: "M4 21V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16 M16 9h2a2 2 0 0 1 2 2v10 M2 21h20 M8 7h4 M8 11h4 M8 15h4",
  tag: "M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z M7.5 7.5h.01",
  lock: "M5 11h14v10H5z M8 11V7a4 4 0 0 1 8 0v4",
  star: "M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3l-5.6 2.9 1.1-6.2L3 9.6l6.2-.9L12 3z",
  calendar: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M16 3v4 M8 3v4 M3 11h18",
  trend: "M3 17l6-6 4 4 8-8 M15 7h6v6",
  bulb: "M9 18h6 M10 22h4 M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.2 1 2.3h6c0-1.1.4-1.8 1-2.3A7 7 0 0 0 12 2z",
  trophy: "M8 21h8 M12 17v4 M7 4h10v5a5 5 0 0 1-10 0V4z M17 5h3v2a3 3 0 0 1-3 3 M7 5H4v2a3 3 0 0 0 3 3",
  pin: "M12 21s-7-6.2-7-12a7 7 0 0 1 14 0c0 5.8-7 12-7 12z M12 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
  receipt: "M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2V3z M9 8h6 M9 12h6 M9 16h4",
  bank: "M3 10l9-6 9 6 M5 10v8 M10 10v8 M14 10v8 M19 10v8 M3 21h18",
  sliders: "M4 21v-7 M4 10V3 M12 21v-9 M12 8V3 M20 21v-5 M20 12V3 M1 14h6 M9 8h6 M17 16h6",
  clipboard: "M9 3h6v4H9z M9 5H6a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3",
  refresh: "M21 12a9 9 0 0 1-15.5 6.3L3 16 M3 12a9 9 0 0 1 15.5-6.3L21 8 M21 3v5h-5 M3 21v-5h5",
  upload: "M12 16V4 M7 9l5-5 5 5 M4 20h16",
};

export function Icon({ name, size = 16, strokeWidth = 1.8, style }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
      style={{ flexShrink: 0, ...style }}>
      <path d={PATHS[name] || ""} />
    </svg>
  );
}
