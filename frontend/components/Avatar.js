"use client";
import { useEffect, useState } from "react";
import Planet from "./Planet";
import Avatar3D from "./avatar3d/Avatar3D";

// ── Options ──────────────────────────────────────────────────────────────────
export const GENDERS = [
  { id: "male", label: "Male" },
  { id: "female", label: "Female" },
  { id: "other", label: "Prefer not to say" },
];

// `for` only decides which styles are listed first for a gender — every style stays pickable.
export const HAIR_STYLES = [
  { id: "short", label: "Short", for: "male" },
  { id: "sidepart", label: "Side part", for: "male" },
  { id: "spiky", label: "Spiky", for: "male" },
  { id: "buzz", label: "Buzz cut", for: "male" },
  { id: "curly", label: "Curly", for: "male" },
  { id: "turban", label: "Turban", for: "male" },
  { id: "bald", label: "Bald", for: "male" },
  { id: "long", label: "Long", for: "female" },
  { id: "bob", label: "Bob", for: "female" },
  { id: "ponytail", label: "Ponytail", for: "female" },
  { id: "bun", label: "Bun", for: "female" },
  { id: "braid", label: "Braid", for: "female" },
  { id: "afro", label: "Afro", for: "female" },
  { id: "hijab", label: "Hijab", for: "female" },
];

export const HAIR_COLORS = [
  { id: "black", hex: "#1c1917" }, { id: "darkbrown", hex: "#3f2a1d" }, { id: "brown", hex: "#6b4226" },
  { id: "auburn", hex: "#8c3b1f" }, { id: "blonde", hex: "#d6a64f" }, { id: "grey", hex: "#9ca3af" },
  { id: "white", hex: "#e5e7eb" }, { id: "emerald", hex: "#10b981" }, { id: "blue", hex: "#3b82f6" },
  { id: "pink", hex: "#ec4899" }, { id: "purple", hex: "#8b5cf6" },
];

export const SKIN_TONES = ["#fde3cf", "#f5cba7", "#e0ac7e", "#c68a5a", "#9a6440", "#6b4329"];

export const FACIAL_HAIR = [
  { id: "none", label: "None" }, { id: "stubble", label: "Stubble" }, { id: "mustache", label: "Mustache" },
  { id: "goatee", label: "Goatee" }, { id: "full", label: "Full beard" },
];

export const GLASSES = [
  { id: "none", label: "None" }, { id: "round", label: "Round" }, { id: "square", label: "Square" }, { id: "shades", label: "Shades" },
];

export const BACKGROUNDS = ["#064e3b", "#047857", "#10b981", "#0f172a", "#1e3a8a", "#581c87", "#9d174d", "#b45309"];

export const OUTFITS = ["#10b981", "#0ea5e9", "#6366f1", "#f43f5e", "#f59e0b", "#e5e7eb", "#1f2937"];

export const DEFAULT_AVATAR = { type: "initials" };

export function presetFor(gender) {
  if (gender === "female") return { type: "person", gender, hair: "long", hairColor: "black", skin: 2, facialHair: "none", glasses: "none", bg: BACKGROUNDS[1], outfit: OUTFITS[0] };
  if (gender === "male") return { type: "person", gender, hair: "short", hairColor: "black", skin: 2, facialHair: "stubble", glasses: "none", bg: BACKGROUNDS[0], outfit: OUTFITS[0] };
  return { type: "person", gender: "other", hair: "curly", hairColor: "darkbrown", skin: 2, facialHair: "none", glasses: "round", bg: BACKGROUNDS[3], outfit: OUTFITS[0] };
}

export function randomAvatar(gender) {
  const pick = a => a[Math.floor(Math.random() * a.length)];
  const g = gender || pick(GENDERS).id;
  const styles = HAIR_STYLES.filter(h => g === "other" || h.for === g);
  return {
    type: "person", gender: g, hair: pick(styles).id,
    hairColor: pick(HAIR_COLORS.slice(0, 7)).id, skin: Math.floor(Math.random() * SKIN_TONES.length),
    facialHair: g === "female" ? "none" : pick(FACIAL_HAIR).id,
    glasses: Math.random() < 0.35 ? pick(GLASSES.slice(1)).id : "none",
    bg: pick(BACKGROUNDS), outfit: pick(OUTFITS),
  };
}

function shade(hex, amt) {
  const n = parseInt(hex.slice(1), 16);
  const c = v => Math.max(0, Math.min(255, Math.round(v + amt)));
  return `rgb(${c(n >> 16)},${c((n >> 8) & 255)},${c(n & 255)})`;
}

// ── Hair layers (viewBox 0 0 100 100; head ellipse centred 50,46) ─────────────
function HairBack({ style, color }) {
  switch (style) {
    case "long":
      return <path d="M29 46 C26 22 40 15 50 15 C62 15 75 22 71 46 L74 80 C66 85 59 82 57 76 L43 76 C40 82 33 85 26 80Z" fill={color} />;
    case "bob":
      return <path d="M28 48 C25 22 40 15 50 15 C61 15 76 22 72 48 L73 64 C64 67 36 67 27 64Z" fill={color} />;
    case "ponytail":
      return <path d="M64 28 C82 30 84 55 77 72 C75 58 72 46 63 38Z" fill={color} />;
    case "bun":
      return <circle cx="50" cy="15" r="9.5" fill={color} />;
    case "braid":
      return (
        <g fill={color}>
          <path d="M29 46 C27 24 40 16 50 16 C61 16 73 24 71 46 L70 56 L30 56Z" />
          {[60, 67, 74, 81].map(y => <ellipse key={y} cx="67" cy={y} rx="4.2" ry="4.6" />)}
        </g>
      );
    case "afro":
      return <circle cx="50" cy="36" r="27" fill={color} />;
    case "hijab":
      return <path d="M24 52 C21 22 37 11 50 11 C63 11 79 22 76 52 L84 100 L16 100Z" fill={color} />;
    default:
      return null;
  }
}

function HairFront({ style, color }) {
  const hi = shade(color.startsWith("#") ? color : "#000000", 28);
  switch (style) {
    case "short":
      return <path d="M30.5 44 C29 24 41 18 51 18 C64 18 72 27 69.5 44 C67 35 60 29.5 50 29.5 C41 29.5 34 34 30.5 44Z" fill={color} />;
    case "buzz":
      return <path d="M31.5 40 C32 25 43 21 50 21 C58 21 68 25 68.5 40 C63 31 57 28.5 50 28.5 C43 28.5 36 31 31.5 40Z" fill={color} opacity="0.85" />;
    case "sidepart":
      return (
        <g>
          <path d="M30 45 C27 23 41 16 53 17 C67 18 73 30 70 45 C68 36 66 32 62 30 C53 33 42 31 36 30 C33 34 31 39 30 45Z" fill={color} />
          <path d="M43 20 C47 24 52 27 61 29" stroke={hi} strokeWidth="1.2" fill="none" opacity="0.6" />
        </g>
      );
    case "spiky":
      return <path d="M31 41 L29.5 28 L36 31 L36 18 L43 25 L48 13 L52.5 24 L59 14 L60.5 25 L67 19 L66.5 29 L71.5 28 L69.5 42 C64 32 57 29.5 50 29.5 C42 29.5 35 33 31 41Z" fill={color} />;
    case "curly":
      return (
        <g fill={color}>
          {[[33, 34, 6.5], [38, 26, 7], [46, 22, 7.5], [55, 22, 7.5], [62, 26, 7], [67, 34, 6.5], [31, 42, 4.5], [69, 42, 4.5]].map(([x, y, r]) => (
            <circle key={`${x}-${y}`} cx={x} cy={y} r={r} />
          ))}
        </g>
      );
    case "afro":
      return <path d="M30 42 C30 30 40 26 50 26 C60 26 70 30 70 42 C66 34 58 31 50 31 C42 31 34 34 30 42Z" fill={color} />;
    case "long": case "bob": case "braid":
      return <path d="M30 45 C29 25 40 18 50 18 C62 18 71 25 70 45 C66 33 58 28 47 30 C40 31.5 34 37 30 45Z" fill={color} />;
    case "ponytail": case "bun":
      return <path d="M30.5 43 C30 25 41 18.5 50 18.5 C61 18.5 70.5 25 69.5 43 C65 33 58 29 50 29 C42 29 35 33 30.5 43Z" fill={color} />;
    case "hijab":
      return <path d="M29 42 C31 25 41 21 50 21 C59 21 69 25 71 42 C65 31 58 28.5 50 28.5 C42 28.5 35 31 29 42Z" fill={shade(color, -18)} />;
    case "turban":
      return (
        <g>
          <path d="M28 39 C25 17 40 9 50 9 C60 9 75 17 72 39 C64 32 57 29.5 50 29.5 C43 29.5 36 32 28 39Z" fill={color} />
          <path d="M31 33 C40 20 58 16 69 30 M33 25 C44 15 58 14 66 22" stroke={shade(color, -30)} strokeWidth="1.4" fill="none" />
        </g>
      );
    default:
      return null;
  }
}

function FacialHair({ kind, color }) {
  switch (kind) {
    case "stubble":
      return <path d="M33 52 C34 66 42 71 50 71 C58 71 66 66 67 52 C64 61 58 64 50 64 C42 64 36 61 33 52Z" fill={color} opacity="0.28" />;
    case "mustache":
      return <path d="M42 58.5 C45 56 48 56.5 50 57.8 C52 56.5 55 56 58 58.5 C55 60 52 59.6 50 59 C48 59.6 45 60 42 58.5Z" fill={color} />;
    case "goatee":
      return (
        <g fill={color}>
          <path d="M42 58.5 C45 56 48 56.5 50 57.8 C52 56.5 55 56 58 58.5 C55 60 52 59.6 50 59 C48 59.6 45 60 42 58.5Z" />
          <path d="M45 64 C46 69 48 71 50 71 C52 71 54 69 55 64 C53 65.5 47 65.5 45 64Z" />
        </g>
      );
    case "full":
      return <path d="M31.5 48 C31 66 40 74 50 74 C60 74 69 66 68.5 48 C66 58 62 61 57 61 C55 58.5 45 58.5 43 61 C38 61 34 58 31.5 48Z" fill={color} />;
    default:
      return null;
  }
}

function Glasses({ kind }) {
  if (kind === "none" || !kind) return null;
  if (kind === "shades") {
    return (
      <g>
        <path d="M34 42 H48 V47 C48 50 46 51 42 51 C37 51 34 49 34 46Z M52 42 H66 V46 C66 49 63 51 58 51 C54 51 52 50 52 47Z" fill="#0b1210" />
        <path d="M48 43.5 H52" stroke="#0b1210" strokeWidth="1.5" />
        <path d="M36 43.5 L40 43.5" stroke="#4ade80" strokeWidth="0.9" opacity="0.7" />
      </g>
    );
  }
  const common = { fill: "rgba(255,255,255,0.12)", stroke: "#111827", strokeWidth: 1.4 };
  return (
    <g>
      {kind === "round"
        ? <><circle cx="41.5" cy="45" r="5.6" {...common} /><circle cx="58.5" cy="45" r="5.6" {...common} /></>
        : <><rect x="35" y="40.5" width="13" height="9" rx="2" {...common} /><rect x="52" y="40.5" width="13" height="9" rx="2" {...common} /></>}
      <path d="M47 44.5 C48.5 43 51.5 43 53 44.5" stroke="#111827" strokeWidth="1.3" fill="none" />
    </g>
  );
}

// ── The SVG person ───────────────────────────────────────────────────────────
export function AvatarSVG({ cfg, size = 40 }) {
  const skin = SKIN_TONES[cfg.skin ?? 2] || SKIN_TONES[2];
  const hairHex = (HAIR_COLORS.find(h => h.id === cfg.hairColor) || HAIR_COLORS[0]).hex;
  const female = cfg.gender === "female";
  const outfit = cfg.outfit || OUTFITS[0];
  const skinShade = shade(skin, -22);
  const showEars = cfg.hair !== "hijab";
  const clip = `av-clip-${size}-${(cfg.bg || "").slice(1)}`;
  return (
    <svg viewBox="0 0 100 100" width={size} height={size} style={{ display: "block", borderRadius: "50%" }} aria-hidden="true">
      <defs><clipPath id={clip}><circle cx="50" cy="50" r="50" /></clipPath></defs>
      <g clipPath={`url(#${clip})`}>
        <rect width="100" height="100" fill={cfg.bg || BACKGROUNDS[0]} />
        <circle cx="50" cy="40" r="34" fill="#fff" opacity="0.06" />
        <HairBack style={cfg.hair} color={hairHex} />
        {/* shoulders + neck */}
        <path d="M14 104 C15 84 30 76 50 76 C70 76 85 84 86 104Z" fill={outfit} />
        <path d="M42 64 H58 V77 C55 81 45 81 42 77Z" fill={skinShade} />
        <path d="M40 78 L50 86 L60 78" stroke={shade(outfit, -35)} strokeWidth="2" fill="none" />
        {showEars && <><ellipse cx="30.5" cy="48" rx="3.6" ry="5" fill={skinShade} /><ellipse cx="69.5" cy="48" rx="3.6" ry="5" fill={skinShade} /></>}
        {/* head */}
        <ellipse cx="50" cy="46" rx={female ? 18.5 : 19.5} ry="22" fill={skin} />
        <FacialHair kind={female ? "none" : cfg.facialHair} color={hairHex} />
        {/* brows, eyes, nose, mouth */}
        <path d={`M37 ${female ? 38.5 : 39} Q41.5 ${female ? 36 : 36.8} 46 38.6 M54 38.6 Q58.5 ${female ? 36 : 36.8} 63 ${female ? 38.5 : 39}`} stroke={shade(hairHex, -10)} strokeWidth={female ? 1.3 : 2} fill="none" strokeLinecap="round" />
        <ellipse cx="41.5" cy="45" rx="2.4" ry="2.7" fill="#1f2937" /><ellipse cx="58.5" cy="45" rx="2.4" ry="2.7" fill="#1f2937" />
        <circle cx="42.3" cy="44.1" r="0.8" fill="#fff" /><circle cx="59.3" cy="44.1" r="0.8" fill="#fff" />
        {female && <path d="M38.5 43 L37 41.6 M61.5 43 L63 41.6" stroke="#1f2937" strokeWidth="1" strokeLinecap="round" />}
        <path d="M50 47 Q48 52.5 50.5 53" stroke={skinShade} strokeWidth="1.3" fill="none" strokeLinecap="round" />
        <path d="M44 58.5 Q50 63.5 56 58.5" stroke={female ? "#be185d" : "#7f1d1d"} strokeWidth={female ? 2 : 1.6} fill="none" strokeLinecap="round" />
        {female && <><circle cx="37" cy="53" r="3" fill="#f472b6" opacity="0.18" /><circle cx="63" cy="53" r="3" fill="#f472b6" opacity="0.18" /></>}
        <Glasses kind={cfg.glasses} />
        <HairFront style={cfg.hair} color={hairHex} />
      </g>
    </svg>
  );
}

function initialsOf(name, email) {
  if (name) return name.split(/\s+/).filter(Boolean).map(n => n[0]).join("").toUpperCase().slice(0, 2);
  if (email) return email[0].toUpperCase();
  return "U";
}

// Renders whatever avatar the user picked: a person (3D; the SVG shows until three.js loads,
// or for good without WebGL), a mini Apex planet, or initials.
// live: animated 3D. Leave it off where many avatars show at once (chat bubbles).
export function AvatarView({ cfg, size = 34, name, email, style, live = false }) {
  const c = cfg || DEFAULT_AVATAR;
  if (c.type === "person") {
    return (
      <div style={{ width: size, height: size, borderRadius: "50%", flexShrink: 0, overflow: "hidden", ...style }}>
        <Avatar3D cfg={c} size={size} live={live} fallback={<AvatarSVG cfg={c} size={size} />} />
      </div>
    );
  }
  if (c.type === "planet") {
    return <Planet size={size} speed={18} glow={0.6} style={style} />;
  }
  return (
    <div style={{ width: size, height: size, borderRadius: "50%", flexShrink: 0, display: "flex", alignItems: "center", justifyContent: "center", background: "linear-gradient(135deg,#10b981,#047857)", color: "#fff", fontWeight: 700, fontSize: Math.round(size * 0.38), ...style }}>
      {initialsOf(name, email)}
    </div>
  );
}

// ── Shared store: one fetch per page load, every <UserAvatar/> re-renders on save ──
const LS_KEY = "apex-avatar-v1";
let cached = null;
let inflight = null;
const listeners = new Set();

function readLocal() {
  try { const v = localStorage.getItem(LS_KEY); return v ? JSON.parse(v) : null; } catch { return null; }
}

function emit(cfg) {
  cached = cfg;
  try { localStorage.setItem(LS_KEY, JSON.stringify(cfg)); } catch {}
  listeners.forEach(fn => fn(cfg));
}

export function useMyAvatar() {
  // localStorage gives an instant paint; the server copy replaces it once fetched
  const [cfg, setCfg] = useState(() => cached || (typeof window !== "undefined" ? readLocal() : null));
  useEffect(() => {
    listeners.add(setCfg);
    if (!cached) {
      if (!inflight) {
        inflight = fetch("/api/avatar", { cache: "no-store" })
          .then(r => (r.ok ? r.json() : null))
          .then(d => { if (d) emit(d.avatar || DEFAULT_AVATAR); })
          .catch(() => {})
          .finally(() => { inflight = null; });
      }
    }
    return () => { listeners.delete(setCfg); };
  }, []);
  return cfg;
}

export async function saveMyAvatar(cfg) {
  const r = await fetch("/api/avatar", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ avatar: cfg }) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "Could not save avatar");
  const d = await r.json();
  emit(d.avatar);
  return d.avatar;
}

export function UserAvatar({ size = 34, name, email, style, live = false }) {
  const cfg = useMyAvatar();
  return <AvatarView cfg={cfg} size={size} name={name} email={email} style={style} live={live} />;
}
