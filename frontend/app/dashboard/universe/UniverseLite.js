"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import Planet from "@/components/Planet";
import { buildPlanetDefs } from "./planets";
import { APEX_HUE } from "@/lib/planetThemes";

// Fallback for browsers without WebGL — the CSS-only version of the universe.
// Apex Universe: Apex is the big green planet in the middle; every feature and agent is
// a small planet orbiting it. Drag to spin the system (vertical drag tilts it), scroll /
// pinch to zoom, hover a planet to slow everything down, click it to warp in.

const RINGS = [
  { r: 0.44, speed: 0.16, size: 58 },
  { r: 0.68, speed: 0.1, size: 54 },
  { r: 0.92, speed: 0.065, size: 52 },
];

function Starfield({ mouseRef }) {
  const ref = useRef(null);
  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas.getContext("2d");
    let w = 0, h = 0, raf = 0;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const stars = Array.from({ length: 260 }, () => ({
      x: Math.random(), y: Math.random(), z: Math.random() * 0.9 + 0.1, tw: Math.random() * Math.PI * 2,
    }));
    let shooting = null;
    const resize = () => {
      w = canvas.clientWidth; h = canvas.clientHeight;
      canvas.width = w * dpr; canvas.height = h * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    const ro = new ResizeObserver(resize); ro.observe(canvas);
    const draw = t => {
      ctx.clearRect(0, 0, w, h);
      const mx = (mouseRef.current.x - 0.5), my = (mouseRef.current.y - 0.5);
      for (const s of stars) {
        const x = ((s.x * w - mx * 40 * s.z) % w + w) % w;
        const y = ((s.y * h - my * 40 * s.z) % h + h) % h;
        const a = 0.35 + 0.65 * Math.abs(Math.sin(t / 900 * s.z + s.tw));
        ctx.fillStyle = s.z > 0.75 ? `rgba(187,247,208,${a})` : `rgba(255,255,255,${a * 0.75})`;
        ctx.beginPath(); ctx.arc(x, y, s.z * 1.3, 0, Math.PI * 2); ctx.fill();
      }
      if (!shooting && Math.random() < 0.004) {
        shooting = { x: Math.random() * w * 0.7, y: Math.random() * h * 0.4, vx: 9 + Math.random() * 6, vy: 3 + Math.random() * 3, life: 1 };
      }
      if (shooting) {
        const s = shooting;
        const g = ctx.createLinearGradient(s.x, s.y, s.x - s.vx * 12, s.y - s.vy * 12);
        g.addColorStop(0, `rgba(187,247,208,${s.life})`); g.addColorStop(1, "rgba(187,247,208,0)");
        ctx.strokeStyle = g; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(s.x, s.y); ctx.lineTo(s.x - s.vx * 12, s.y - s.vy * 12); ctx.stroke();
        s.x += s.vx; s.y += s.vy; s.life -= 0.02;
        if (s.life <= 0) shooting = null;
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(raf); ro.disconnect(); };
  }, [mouseRef]);
  return <canvas ref={ref} style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none" }} />;
}

export default function UniverseLite() {
  const router = useRouter();
  const { data: session } = useSession();
  const role = session?.user?.role || "employee";
  const [agents, setAgents] = useState([]);
  const [access, setAccess] = useState(null);
  const [hover, setHover] = useState(null);
  const [warp, setWarp] = useState(null); // planet being warped into
  const [dims, setDims] = useState({ w: 0, h: 0 });

  const stageRef = useRef(null);
  const planetEls = useRef({});
  const mouseRef = useRef({ x: 0.5, y: 0.5 });
  const motion = useRef({ rot: 0, vel: 0, tilt: 0.42, zoom: 1, drag: null, hover: false, lastT: 0 });

  useEffect(() => {
    Promise.all([
      fetch("/api/agents", { cache: "no-store" }).then(r => (r.ok ? r.json() : { agents: [] })).catch(() => ({ agents: [] })),
      fetch("/api/access/me", { cache: "no-store" }).then(r => (r.ok ? r.json() : null)).catch(() => null),
    ]).then(([d, acc]) => { setAccess(acc); setAgents(d.agents || []); });
  }, []);

  const planets = useMemo(() => {
    const all = buildPlanetDefs(agents, role, access);
    // spread each ring's planets evenly, rings offset so they don't line up
    return all.map(p => {
      const same = all.filter(q => q.ring === p.ring);
      const idx = same.indexOf(p);
      return { ...p, phase: (idx / same.length) * Math.PI * 2 + p.ring * 0.9 };
    });
  }, [agents, role, access]);

  useEffect(() => {
    const el = stageRef.current;
    const ro = new ResizeObserver(() => setDims({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // The animation loop writes transforms straight to the DOM — no React render per frame.
  useEffect(() => {
    let raf = 0;
    const m = motion.current;
    const tick = t => {
      const dt = Math.min(0.05, m.lastT ? (t - m.lastT) / 1000 : 0.016);
      m.lastT = t;
      if (!m.drag) {
        const target = m.hover ? 0.12 : 1;
        m.vel += (target - m.vel) * Math.min(1, dt * 2.5); // ease back to cruising speed after a fling
      }
      if (!m.drag) m.rot += m.vel * dt;
      const { w, h } = dims;
      if (w && h) {
        // portrait (phones): stand the orbits upright so they use the screen's height
        const portrait = h > w * 1.15;
        const base = (portrait ? Math.min(h * 0.44, w * 0.95) : Math.min(w * 0.46, h * 0.88)) * m.zoom;
        const sizeK = portrait ? 0.72 : 1;
        const cx = w / 2, cy = h / 2;
        for (const p of planets) {
          const el = planetEls.current[p.id];
          if (!el) continue;
          const ring = RINGS[p.ring];
          const a = p.phase + m.rot * ring.speed * 1.5;
          const major = Math.cos(a) * ring.r * base, minor = Math.sin(a) * ring.r * base * m.tilt;
          const x = portrait ? minor : major;
          const y = portrait ? major : minor;
          const depth = Math.sin(a); // -1 back … +1 front
          const scale = (0.72 + 0.28 * (depth + 1) / 2 + 0.06) * Math.max(0.75, m.zoom) * sizeK;
          el.style.transform = `translate(${cx + x}px, ${cy + y}px) translate(-50%, -50%) scale(${scale})`;
          el.style.zIndex = depth > 0 ? 20 + Math.round(depth * 10) : 2 + Math.round((depth + 1) * 5);
          el.style.opacity = String(0.55 + 0.45 * (depth + 1) / 2);
        }
        const orbitSvg = stageRef.current?.querySelector("[data-orbits]");
        if (orbitSvg) {
          orbitSvg.querySelectorAll("ellipse").forEach((e, i) => {
            e.setAttribute(portrait ? "ry" : "rx", RINGS[i].r * base);
            e.setAttribute(portrait ? "rx" : "ry", RINGS[i].r * base * m.tilt);
          });
        }
        const core = stageRef.current?.querySelector("[data-core]");
        if (core) core.style.transform = `translate(-50%, -50%) scale(${m.zoom})`;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [planets, dims]);

  // Drag to spin / tilt (with fling inertia), wheel to zoom.
  function onPointerDown(e) {
    if (e.button !== 0) return;
    const m = motion.current;
    m.drag = { x: e.clientX, y: e.clientY, t: performance.now(), moved: 0 };
    m.vel = 0;
    m.suppressClick = false;
  }
  function onPointerMove(e) {
    const rect = stageRef.current.getBoundingClientRect();
    mouseRef.current = { x: (e.clientX - rect.left) / rect.width, y: (e.clientY - rect.top) / rect.height };
    const m = motion.current;
    if (!m.drag) return;
    const dx = e.clientX - m.drag.x, dy = e.clientY - m.drag.y;
    const now = performance.now();
    const dtt = Math.max(1, now - m.drag.t) / 1000;
    m.drag.moved += Math.abs(dx) + Math.abs(dy);
    if (m.drag.moved > 4 && !m.drag.captured) {
      try { stageRef.current.setPointerCapture(e.pointerId); } catch {}
      m.drag.captured = true;
    }
    const spin = dx / 60;
    m.rot += spin;
    m.vel = Math.max(-25, Math.min(25, spin / dtt));
    m.tilt = Math.max(0.12, Math.min(0.85, m.tilt + dy / 500));
    m.drag.x = e.clientX; m.drag.y = e.clientY; m.drag.t = now;
  }
  function onPointerUp() {
    const m = motion.current;
    m.suppressClick = !!m.drag && m.drag.moved > 6; // a drag that ends on a planet isn't a click
    m.drag = null;
  }
  useEffect(() => {
    const el = stageRef.current;
    const onWheel = e => {
      e.preventDefault();
      const m = motion.current;
      m.zoom = Math.max(0.55, Math.min(1.6, m.zoom * (e.deltaY > 0 ? 0.92 : 1.08)));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  function open(p) {
    const m = motion.current;
    if (m.suppressClick) { m.suppressClick = false; return; }
    setWarp(p);
    setTimeout(() => router.push(p.path), 650);
  }

  const portrait = dims.h > dims.w * 1.15;
  const coreSize = Math.max(90, (portrait ? Math.min(dims.h * 0.44, dims.w * 0.95) * 0.42 : Math.min(dims.w * 0.46, dims.h * 0.88) * 0.48));

  return (
    <div className="universe-outer"
      style={{ flex: 1, minHeight: 0, position: "relative", overflow: "hidden" }}>
      <style>{`
        .universe-outer{width:100%;height:100%}
        @keyframes coreAura{0%,100%{opacity:.55;transform:translate(-50%,-50%) scale(1)}50%{opacity:.9;transform:translate(-50%,-50%) scale(1.07)}}
        @keyframes uniFade{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
        @keyframes warpIn{to{transform:translate(-50%,-50%) scale(14);opacity:0}}
        .uni-planet{position:absolute;left:0;top:0;display:flex;flex-direction:column;align-items:center;gap:6px;cursor:pointer;background:none;border:none;padding:0;color:#fff;font-family:inherit;will-change:transform}
        .uni-planet:focus-visible{outline:none}
        .uni-planet:focus-visible .uni-orb,.uni-planet:hover .uni-orb{filter:brightness(1.25) drop-shadow(0 0 14px rgba(74,222,128,.8))}
        .uni-label{font-size:11.5px;font-weight:600;white-space:nowrap;padding:3px 10px;border-radius:99px;background:rgba(0,0,0,.55);border:1px solid rgba(74,222,128,.25);backdrop-filter:blur(6px);color:rgba(255,255,255,.9);transition:all .2s}
        .uni-planet:hover .uni-label,.uni-planet:focus-visible .uni-label{background:rgba(16,185,129,.35);border-color:#4ade80;color:#fff}
        .uni-icon{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:18px;pointer-events:none;text-shadow:0 1px 6px rgba(0,0,0,.8);z-index:5}
      `}</style>

      {/* deepen the background video here so the system pops */}
      <div style={{ position: "absolute", inset: 0, background: "radial-gradient(ellipse at center, rgba(2,20,12,0.35) 0%, rgba(0,0,0,0.75) 70%)" }} />
      <Starfield mouseRef={mouseRef} />

      <div ref={stageRef}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
        onPointerLeave={() => { mouseRef.current = { x: 0.5, y: 0.5 }; }}
        style={{ position: "absolute", inset: 0, cursor: "grab", touchAction: "none", userSelect: "none" }}>

        {/* orbit paths */}
        <svg data-orbits style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none", zIndex: 1 }}>
          {RINGS.map((_, i) => (
            <ellipse key={i} cx={dims.w / 2} cy={dims.h / 2} rx="0" ry="0" fill="none"
              stroke="rgba(74,222,128,0.22)" strokeWidth="1" strokeDasharray={i === 2 ? "3 7" : undefined} />
          ))}
        </svg>

        {/* the core: Apex */}
        <div data-core style={{ position: "absolute", left: "50%", top: "50%", zIndex: 12, transform: "translate(-50%, -50%)", pointerEvents: "none" }}>
          <div style={{ position: "absolute", left: "50%", top: "50%", width: coreSize * 1.9, height: coreSize * 1.9, borderRadius: "50%", background: "radial-gradient(circle, rgba(16,185,129,0.35) 0%, rgba(16,185,129,0.08) 45%, transparent 70%)", animation: "coreAura 5s ease-in-out infinite" }} />
          <Planet size={coreSize} speed={60} glow={1.4} />
          <div style={{ position: "absolute", left: "50%", top: "50%", transform: "translate(-50%, -50%)", textAlign: "center", pointerEvents: "none" }}>
            <p style={{ margin: 0, fontSize: coreSize * 0.2, fontWeight: 800, letterSpacing: "0.12em", color: "#fff", textShadow: "0 0 18px rgba(74,222,128,0.9), 0 2px 8px rgba(0,0,0,0.8)" }}>APEX</p>
            <p style={{ margin: 0, fontSize: Math.max(7, coreSize * 0.05), fontWeight: 600, letterSpacing: "0.22em", color: "rgba(220,252,231,0.85)", textShadow: "0 1px 6px rgba(0,0,0,0.9)", whiteSpace: "nowrap" }}>AI · RP TECH</p>
          </div>
        </div>

        {/* feature + agent planets */}
        {planets.map(p => {
          const size = RINGS[p.ring].size;
          return (
            <button key={p.id} className="uni-planet"
              ref={el => { if (el) planetEls.current[p.id] = el; else delete planetEls.current[p.id]; }}
              onClick={() => open(p)}
              onMouseEnter={() => { motion.current.hover = true; setHover(p); }}
              onMouseLeave={() => { motion.current.hover = false; setHover(h => (h?.id === p.id ? null : h)); }}
              onFocus={() => { motion.current.hover = true; setHover(p); }}
              onBlur={() => { motion.current.hover = false; setHover(null); }}
              aria-label={`${p.label} — ${p.sub}`}
              style={{ transform: "translate(-200px,-200px)" }}>
              <div className="uni-orb" style={{ position: "relative", transition: "filter .2s" }}>
                <Planet size={size} speed={14 + (p.hue % 30) / 4} hue={p.hue - APEX_HUE} glow={0.8} ring={!!p.agent} />
                <span className="uni-icon">{p.icon}</span>
              </div>
              <span className="uni-label">{p.label}</span>
            </button>
          );
        })}

        {/* warp transition into the clicked planet */}
        {warp && (
          <div style={{ position: "absolute", left: "50%", top: "50%", zIndex: 60, animation: "warpIn .65s cubic-bezier(.6,0,.9,.4) forwards", transform: "translate(-50%,-50%)" }}>
            <Planet size={90} hue={warp.hue - APEX_HUE} glow={2} />
          </div>
        )}
      </div>

      {/* info card for the hovered planet */}
      <div style={{ position: "absolute", left: 16, bottom: 16, zIndex: 40, pointerEvents: "none", maxWidth: 300 }}>
        {hover ? (
          <div key={hover.id} style={{ padding: "12px 16px", borderRadius: 14, background: "rgba(0,0,0,0.6)", border: "1px solid rgba(74,222,128,0.3)", backdropFilter: "blur(10px)", animation: "uniFade .25s ease both" }}>
            <p style={{ margin: 0, fontSize: 14, fontWeight: 700, color: "#fff" }}>{hover.icon} {hover.label}</p>
            <p style={{ margin: "3px 0 0", fontSize: 12, color: "rgba(255,255,255,0.65)" }}>{hover.sub}</p>
            <p style={{ margin: "6px 0 0", fontSize: 10.5, color: "#4ade80", fontWeight: 600 }}>Click to enter →</p>
          </div>
        ) : (
          <p style={{ margin: 0, fontSize: 11, color: "rgba(255,255,255,0.45)", lineHeight: 1.6 }}>
            Drag to spin · drag up/down to tilt · scroll to zoom<br />Click any planet to open it
          </p>
        )}
      </div>
    </div>
  );
}
