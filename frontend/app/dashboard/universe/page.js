"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import Link from "next/link";
import Planet from "@/components/Planet";
import { UserAvatar } from "@/components/Avatar";
import UniverseLite from "./UniverseLite";
import { buildPlanetDefs } from "./planets";
import { createSound } from "./sound";

// Apex Universe — full-screen 3D home. The dashboard layout hides its sidebar and header
// on this route; the ☰ button here brings the menu back as an overlay.

const SOUND_KEY = "apex-universe-sound";

function hasWebGL() {
  try {
    const c = document.createElement("canvas");
    return !!(window.WebGLRenderingContext && (c.getContext("webgl2") || c.getContext("webgl")));
  } catch { return false; }
}

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

export default function UniversePage() {
  const router = useRouter();
  const { data: session } = useSession();
  const role = session?.user?.role || "employee";
  const name = session?.user?.name || session?.user?.email?.split("@")[0] || "";
  const firstName = name.split(" ")[0];

  const mountRef = useRef(null);
  const engineRef = useRef(null);
  const soundRef = useRef(null);
  const [webgl, setWebgl] = useState(null); // null = not checked yet
  const [engineReady, setEngineReady] = useState(false);
  const [agents, setAgents] = useState(null);
  const [access, setAccess] = useState(null);
  const [hover, setHover] = useState(null);
  const [warp, setWarp] = useState(null);
  const [soundOn, setSoundOn] = useState(true);

  useEffect(() => {
    const ok = hasWebGL();
    let on = true;
    try { on = localStorage.getItem(SOUND_KEY) !== "off"; } catch {}
    // one-time client-only checks (WebGL support, saved sound preference)
    setWebgl(ok); // eslint-disable-line react-hooks/set-state-in-effect
    setSoundOn(on);
  }, []);

  useEffect(() => {
    // agents + page access together, so planets appear once with the right set
    Promise.all([
      fetch("/api/agents", { cache: "no-store" }).then(r => (r.ok ? r.json() : { agents: [] })).catch(() => ({ agents: [] })),
      fetch("/api/access/me", { cache: "no-store" }).then(r => (r.ok ? r.json() : null)).catch(() => null),
    ]).then(([d, acc]) => { setAccess(acc); setAgents(d.agents || []); });
  }, []);

  // load the destination while the camera is still flying, so landing doesn't wait for it
  // (in `next dev` the fetch is also what compiles the route)
  const warmed = useRef(new Set());
  const warm = useCallback(path => {
    if (warmed.current.has(path)) return;
    warmed.current.add(path);
    try { router.prefetch(path); } catch {}
    if (process.env.NODE_ENV !== "production") fetch(path, { credentials: "same-origin" }).catch(() => {});
  }, [router]);

  // boot the 3D scene (three.js is loaded only on this page)
  useEffect(() => {
    if (!webgl || !mountRef.current) return;
    let disposed = false;
    const sound = createSound();
    let on = true;
    try { on = localStorage.getItem(SOUND_KEY) !== "off"; } catch {}
    sound.setEnabled(on);
    soundRef.current = sound;
    const reduced = !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    import("./engine").then(({ createUniverse }) => {
      if (disposed || !mountRef.current) return;
      engineRef.current = createUniverse(mountRef.current, {
        sound,
        reducedMotion: reduced,
        onHover: def => { setHover(def); if (def) warm(def.path); },
        onSelect: (def, phase) => {
          if (phase === "start") {
            setWarp(def);
            warm(def.path);
            // the dashboard layout owns the landing overlay, so it carries on across the route change
            window.dispatchEvent(new CustomEvent("apex:warp", { detail: { label: def.label, icon: def.icon, hue: def.hue } }));
          } else router.push(def.path);
        },
      });
      setEngineReady(true);
    });
    return () => {
      disposed = true;
      engineRef.current?.dispose();
      engineRef.current = null;
      setEngineReady(false);
      sound.dispose();
      soundRef.current = null;
    };
  }, [webgl, router, warm]);

  useEffect(() => {
    if (!engineReady || agents === null) return;
    engineRef.current?.setPlanets(buildPlanetDefs(agents, role, access));
  }, [engineReady, agents, role, access]);

  function toggleSound() {
    const next = !soundOn;
    setSoundOn(next);
    soundRef.current?.setEnabled(next);
    try { localStorage.setItem(SOUND_KEY, next ? "on" : "off"); } catch {}
  }

  if (webgl === false) return <UniverseLite />;

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden", background: "#03140d", color: "#fff" }}>
      <style>{`
        .uni3d-label{position:absolute;left:0;top:0;display:flex;align-items:center;gap:7px;padding:6px 14px 6px 10px;border-radius:99px;
          background:rgba(2,16,10,.62);border:1px solid color-mix(in srgb, var(--lc, #4ade80) 45%, transparent);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);
          color:rgba(236,253,245,.92);font:600 13.5px/1 Poppins,system-ui,sans-serif;white-space:nowrap;cursor:pointer;
          transition:opacity .35s, background .2s, border-color .2s, box-shadow .2s;will-change:transform;letter-spacing:.01em}
        .uni3d-label .uni3d-ico{font-size:15px}
        @media(max-width:640px){.uni3d-label{font-size:11.5px;padding:5px 10px 5px 8px}.uni3d-label .uni3d-ico{font-size:12px}}
        .uni3d-label.is-hover,.uni3d-label:focus-visible{background:color-mix(in srgb, var(--lc, #4ade80) 42%, rgba(2,16,10,.6));border-color:var(--lc, #4ade80);color:#fff;outline:none;box-shadow:0 0 24px color-mix(in srgb, var(--lc, #4ade80) 55%, transparent)}
        .uni3d-label .uni3d-ico{color:var(--lc, #4ade80)}
        @keyframes uni3dTitle{0%{opacity:0;letter-spacing:.9em;filter:blur(10px)}100%{opacity:1;letter-spacing:.42em;filter:blur(0)}}
        @media(max-width:640px){.uni3d-title{margin-top:46px!important}}
        @keyframes uni3dFade{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
        .uni3d-btn{display:flex;align-items:center;justify-content:center;height:40px;min-width:40px;padding:0 12px;gap:8px;border-radius:12px;
          background:rgba(2,16,10,.55);border:1px solid rgba(74,222,128,.25);color:rgba(236,253,245,.9);cursor:pointer;
          backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);font:600 12.5px Poppins,system-ui,sans-serif;transition:all .2s}
        .uni3d-btn:hover{background:rgba(16,185,129,.3);border-color:#4ade80;color:#fff}
        .uni3d-status{display:flex;align-items:center;gap:8px;padding:7px 16px;border-radius:99px;border:1px solid rgba(74,222,128,.28);
          background:linear-gradient(90deg,rgba(16,185,129,.12),rgba(16,185,129,.04));color:rgba(236,253,245,.85);font:600 12px Poppins,system-ui,sans-serif;letter-spacing:.04em}
        .uni3d-dot{width:7px;height:7px;border-radius:50%;background:#4ade80;box-shadow:0 0 10px #4ade80;animation:uni3dPulse 1.8s ease-in-out infinite}
        @keyframes uni3dPulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.45;transform:scale(.7)}}
        @media(max-width:640px){.uni3d-status{display:none}}
        .uni3d-hud{position:absolute;inset:0;pointer-events:none;z-index:3;animation:uni3dFade 1s ease 3.6s both;
          box-shadow:inset 0 0 140px rgba(16,185,129,.16), inset 0 0 2px rgba(74,222,128,.25)}
        .uni3d-ruler{position:absolute;top:28%;bottom:28%;width:14px;
          background:repeating-linear-gradient(to bottom, rgba(134,239,172,.45) 0 1px, transparent 1px 14px);
          -webkit-mask:linear-gradient(transparent, #000 20%, #000 80%, transparent);mask:linear-gradient(transparent, #000 20%, #000 80%, transparent)}
        .uni3d-ruler::after{content:"";position:absolute;top:0;bottom:0;width:1px;background:linear-gradient(transparent, rgba(134,239,172,.5), transparent)}
        .uni3d-ruler.is-left{left:14px}.uni3d-ruler.is-left::after{left:0}
        .uni3d-ruler.is-right{right:14px;transform:scaleX(-1)}.uni3d-ruler.is-right::after{left:0}
        .uni3d-corner{position:absolute;width:34px;height:34px;border:0 solid rgba(134,239,172,.55);bottom:12px}
        .uni3d-corner.is-br{right:12px;border-right-width:1.5px;border-bottom-width:1.5px;border-bottom-right-radius:6px}
        .uni3d-radar{position:absolute;right:30px;bottom:30px;width:96px;height:96px;border-radius:50%;overflow:hidden;
          background:radial-gradient(circle, rgba(16,185,129,.18), rgba(2,16,10,.55) 70%);border:1px solid rgba(134,239,172,.4);
          box-shadow:0 0 24px rgba(16,185,129,.25), inset 0 0 0 16px rgba(134,239,172,.03), inset 0 0 0 17px rgba(134,239,172,.18), inset 0 0 0 33px rgba(134,239,172,.02), inset 0 0 0 34px rgba(134,239,172,.14)}
        .uni3d-radar-sweep{position:absolute;inset:0;border-radius:50%;background:conic-gradient(from 0deg, rgba(74,222,128,.55), rgba(74,222,128,0) 70deg, transparent);animation:uni3dSpin 4s linear infinite}
        .uni3d-radar-dots{position:absolute;left:50%;top:50%;width:0;height:0;animation:uni3dSpin 125.6s linear infinite reverse}
        .uni3d-radar-dots i{position:absolute;left:-2.5px;top:-2.5px;width:5px;height:5px;border-radius:50%;background:#bbf7d0;box-shadow:0 0 6px #4ade80}
        .uni3d-radar b{position:absolute;left:50%;top:50%;width:10px;height:10px;margin:-5px;border-radius:50%;background:#4ade80;box-shadow:0 0 12px #4ade80}
        @keyframes uni3dSpin{to{transform:rotate(360deg)}}
        @media(max-width:640px){.uni3d-ruler,.uni3d-radar{display:none}}
        @media(prefers-reduced-motion:reduce){.uni3d-radar-sweep,.uni3d-radar-dots{animation:none}}
      `}</style>

      <div ref={mountRef} style={{ position: "absolute", inset: 0 }} />

      {/* soft vignette so the edges melt into space */}
      <div style={{ position: "absolute", inset: 0, pointerEvents: "none", background: "radial-gradient(ellipse at center, transparent 60%, rgba(0,8,4,0.4) 100%)" }} />

      {/* title: stays at the top centre */}
      <div style={{ position: "absolute", left: 0, right: 0, top: 18, textAlign: "center", pointerEvents: "none", zIndex: 4 }}>
        <p className="uni3d-title" style={{ margin: 0, paddingLeft: "0.42em", fontSize: "clamp(16px, 2.2vw, 26px)", fontWeight: 800, color: "#ecfdf5", textShadow: "0 0 22px rgba(74,222,128,0.7)", animation: "uni3dTitle 2.4s ease 0.4s both" }}>
          APEX UNIVERSE
        </p>
      </div>

      {/* HUD frame: side rulers, a corner bracket and a radar of the ring */}
      <div className="uni3d-hud" aria-hidden="true">
        <div className="uni3d-ruler is-left" /><div className="uni3d-ruler is-right" />
        <div className="uni3d-corner is-br" />
        {agents !== null && (
          <div className="uni3d-radar">
            <div className="uni3d-radar-sweep" />
            <div className="uni3d-radar-dots">
              {buildPlanetDefs(agents, role, access).map((d, i, all) => (
                <i key={d.id} style={{ transform: `rotate(${(i / all.length) * 360}deg) translateX(34px)` }} />
              ))}
            </div>
            <b />
          </div>
        )}
      </div>

      {/* top-centre: live status, once the intro title has gone */}
      {agents !== null && (
        <div style={{ position: "absolute", top: 58, left: 0, right: 0, display: "flex", justifyContent: "center", pointerEvents: "none", zIndex: 4, animation: "uni3dFade .8s ease 2.6s both" }}>
          <div className="uni3d-status">
            <span className="uni3d-dot" />
            <span>{buildPlanetDefs(agents, role, access).length} worlds online</span>
            {agents.length > 0 && <><span style={{ opacity: 0.35 }}>·</span><span>{agents.length} agent{agents.length > 1 ? "s" : ""} active</span></>}
          </div>
        </div>
      )}

      {/* top-left: menu + brand */}
      <div style={{ position: "absolute", top: 16, left: 16, display: "flex", alignItems: "center", gap: 10, zIndex: 5, animation: "uni3dFade .6s ease 1.2s both" }}>
        <button className="uni3d-btn" aria-label="Open menu" title="Menu" onClick={() => window.dispatchEvent(new Event("apex:open-nav"))}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="12" x2="21" y2="12" /><line x1="3" y1="18" x2="21" y2="18" /></svg>
        </button>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <Planet size={34} speed={20} glow={0.9} ring />
          <div>
            <p style={{ margin: 0, fontSize: 15, fontWeight: 800, letterSpacing: "0.14em", textShadow: "0 0 12px rgba(74,222,128,0.6)" }}>APEX</p>
            {firstName && <p style={{ margin: 0, fontSize: 11, color: "rgba(236,253,245,0.6)" }}>{greeting()}, {firstName}</p>}
          </div>
        </div>
      </div>

      {/* top-right: sound + avatar */}
      <div style={{ position: "absolute", top: 16, right: 16, display: "flex", alignItems: "center", gap: 10, zIndex: 5, animation: "uni3dFade .6s ease 1.3s both" }}>
        <button className="uni3d-btn" onClick={toggleSound} aria-pressed={soundOn} title={soundOn ? "Mute sounds" : "Turn sounds on"}>
          {soundOn ? (
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" /><path d="M15.5 8.5a5 5 0 0 1 0 7" /><path d="M19 5a10 10 0 0 1 0 14" /></svg>
          ) : (
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" /><line x1="22" y1="9" x2="16" y2="15" /><line x1="16" y1="9" x2="22" y2="15" /></svg>
          )}
          <span className="hidden sm:inline">{soundOn ? "Sound on" : "Muted"}</span>
        </button>
        <Link href="/dashboard/profile" title="My profile" style={{ borderRadius: "50%", boxShadow: "0 0 0 2px rgba(74,222,128,0.5), 0 0 18px rgba(74,222,128,0.35)" }}>
          <UserAvatar size={40} name={session?.user?.name} email={session?.user?.email} />
        </Link>
      </div>

      {/* hovered planet card */}
      <div style={{ position: "absolute", left: 16, bottom: 16, zIndex: 5, pointerEvents: "none", maxWidth: 340 }}>
        {hover && !warp ? (
          <div key={hover.id} style={{ padding: "14px 18px", borderRadius: 16, background: "rgba(2,16,10,0.7)", border: "1px solid rgba(74,222,128,0.35)", backdropFilter: "blur(12px)", boxShadow: "0 0 30px rgba(16,185,129,0.2)", animation: "uni3dFade .25s ease both" }}>
            <p style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>{hover.icon} {hover.label}</p>
            <p style={{ margin: "4px 0 0", fontSize: 12.5, color: "rgba(236,253,245,0.7)" }}>{hover.sub}</p>
            <p style={{ margin: "8px 0 0", fontSize: 11, color: "#4ade80", fontWeight: 700, letterSpacing: "0.06em" }}>CLICK TO LAND →</p>
          </div>
        ) : (
          <p style={{ margin: 0, fontSize: 11.5, color: "rgba(236,253,245,0.45)", lineHeight: 1.7, animation: "uni3dFade .6s ease 2s both" }}>
            Drag to explore · scroll to zoom<br />Hover a planet, click to land
          </p>
        )}
      </div>

    </div>
  );
}
