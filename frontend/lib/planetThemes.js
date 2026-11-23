// One colour per planet of the Apex Universe. The planet is drawn in that colour, and the page
// it leads to takes the same colour (accents, glow and the backdrop planet), so landing on a
// planet feels like arriving on it. Everything stays in Apex's green-to-cyan family; the Apex
// globe itself is the classic emerald.

export const APEX_HUE = 158;

// hue in degrees, per Universe planet id
export const PLANET_HUES = {
  write: 84,
  inventory: 100,
  pdf: 118,
  general: 136,
  sales: 172,
  sap: 188,
  myfiles: 202,
  profile: 216,
  admin: 230,
};
const AGENT_HUES = [194, 126, 178, 108, 222, 146, 92, 210];

// stable per agent id, so an agent's planet and its page always match
export function agentHue(id) {
  let h = 0;
  for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return AGENT_HUES[h % AGENT_HUES.length];
}

// route -> planet id (longest prefix wins); routes without a planet keep Apex green
const ROUTES = [
  ["/dashboard/sap-chat", "sap"],
  ["/dashboard/write", "write"],
  ["/dashboard/sales", "sales"],
  ["/dashboard/my-files", "myfiles"],
  ["/dashboard/invoice-extractor", "pdf"],
  ["/dashboard/po-tracker", "inventory"],
  ["/dashboard/profile", "profile"],
  ["/dashboard/admin", "admin"],
];

export function hueForPath(pathname) {
  if (!pathname) return null;
  if (pathname === "/dashboard") return PLANET_HUES.general;
  const agent = pathname.match(/^\/dashboard\/agents\/([^/]+)/);
  if (agent) return agentHue(decodeURIComponent(agent[1]));
  const hit = ROUTES.find(([prefix]) => pathname === prefix || pathname.startsWith(prefix + "/"));
  return hit ? PLANET_HUES[hit[1]] : null;
}

function hsl(h, s, l) {
  s /= 100; l /= 100;
  const k = n => (n + h / 30) % 12;
  const a = s * Math.min(l, 1 - l);
  const f = n => Math.round(255 * (l - a * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1))));
  return [f(0), f(8), f(4)];
}
const hex = rgb => "#" + rgb.map(v => v.toString(16).padStart(2, "0")).join("");

// The --pa* palette for a hue: the same lightness steps as the emerald shades the pages were
// written with (#10b981, #4ade80, #059669 …), so a page reads the same in any planet colour.
export function themeVars(hue) {
  const main = hsl(hue, 84, 40), light = hsl(hue, 69, 58), xl = hsl(hue, 72, 67);
  return {
    "--pa": hex(main), "--pa-rgb": main.join(","),
    "--pa-l": hex(light), "--pa-l-rgb": light.join(","),
    "--pa-xl": hex(xl), "--pa-xl-rgb": xl.join(","),
    "--pa-xxl": hex(hsl(hue, 76, 80)), "--pa-pale": hex(hsl(hue, 81, 90)),
    "--pa-d": hex(hsl(hue, 94, 30)), "--pa-dd": hex(hsl(hue, 93, 24)), "--pa-ddd": hex(hsl(hue, 89, 21)),
    "--pa-shift": `${hue - APEX_HUE}deg`,
  };
}
export const THEME_VAR_NAMES = Object.keys(themeVars(APEX_HUE));

// CSS colour for a hue, for things drawn outside the page theme (planet labels, landing overlay)
export const hueColor = (hue, l = 58) => hex(hsl(hue, 70, l));
