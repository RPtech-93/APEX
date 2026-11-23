"use client";
import { useEffect, useMemo, useRef, useState } from "react";

// 3D avatar. live=true: animated (blinks, breathes, follows the cursor, waves on hover).
// live=false: a crisp cached snapshot — for places that show many avatars at once.
// three.js loads lazily: `fallback` (the flat avatar) shows until it is ready, or for good
// if the browser has no WebGL.
let mgr = null, mgrPromise = null;
const loadManager = () => (mgrPromise ||= import("./manager").then(m => (mgr = m)));

function hasWebGL() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); } catch { return false; }
}
let glOk = null;

export default function Avatar3D({ cfg, size = 40, live = false, fallback = null }) {
  const canvasRef = useRef(null);
  const [ready, setReady] = useState(() => !!mgr);
  const cfgKey = JSON.stringify(cfg);
  const dpr = typeof window !== "undefined" ? Math.min(window.devicePixelRatio || 1, 2) : 1;
  const px = Math.round(size * dpr);

  useEffect(() => {
    if (mgr) return;
    if (glOk === null) glOk = hasWebGL();
    if (!glOk) return;
    let alive = true;
    loadManager().then(() => { if (alive) setReady(true); });
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    if (!ready || !live || !canvasRef.current) return;
    return mgr.attachLive(canvasRef.current, JSON.parse(cfgKey));
  }, [ready, live, cfgKey]);

  const src = useMemo(() => (ready && !live ? mgr.snapshot(JSON.parse(cfgKey), Math.max(64, Math.round(px * 1.5))) : null), [ready, live, cfgKey, px]);

  if (!ready) return fallback;
  const bg = cfg.bg || "#047857";
  return (
    <div style={{
      width: size, height: size, borderRadius: "50%", overflow: "hidden", flexShrink: 0, position: "relative",
      background: `radial-gradient(circle at 35% 28%, color-mix(in srgb, ${bg} 65%, white) 0%, ${bg} 52%, color-mix(in srgb, ${bg} 55%, black) 100%)`,
      boxShadow: "inset 0 0 0 1px rgba(255,255,255,0.12)",
    }}>
      {live
        ? <canvas ref={canvasRef} width={px} height={px} style={{ width: size, height: size, display: "block" }} />
        : src && <img src={src} alt="" width={size} height={size} draggable={false} style={{ width: size, height: size, display: "block" }} />}
    </div>
  );
}
