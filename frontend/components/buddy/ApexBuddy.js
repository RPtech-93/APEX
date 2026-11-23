"use client";
import { useEffect, useRef, useState } from "react";
import { useRouter, usePathname } from "next/navigation";

// APEX buddy — the little satellite robot that keeps you company on every page.
// Click it for something fun (it never repeats until it has done everything), drag it
// anywhere, hover for the × to tuck it away. Purely for fun for now; real functions later.

const POS_KEY = "apex-buddy-pos-v1";
const HIDE_KEY = "apex-buddy-hidden";
const GREET_KEY = "apex-buddy-greeted";
const HINT_KEY = "apex-buddy-hinted";
const SOUND_KEY = "apex-universe-sound";
const SLEEP_AFTER_MS = 80000;

const JOKES = [
  "Why did the invoice go to therapy? Too many unresolved line items. 🧾",
  "I asked SAP for a date. It returned 31.12.9999. 📅",
  "My favourite exercise? Running reports. 🏃",
  "Why don't robots panic? We have nerves of steel… and very good cooling. 🧊",
  "Excel and I are close. We have a lot of cells in common. 📊",
  "A GPU walks into a bar. It orders 10,000 drinks — in parallel. 🍹",
  "I'd tell you a UDP joke, but you might not get it. 📡",
];

const TIPS = [
  { text: "Tip: drop several PDFs into the PDF Extractor at once — I'll fill one Excel for all of them. 📄", cta: { label: "Open PDF Extractor", href: "/dashboard/invoice-extractor" } },
  { text: "Tip: ask SAP Data things like “top 5 brands this month vs last month”. 📈", cta: { label: "Ask SAP Data", href: "/dashboard/sap-chat" } },
  { text: "Tip: upload Excel files to My Files, then chat with them like a colleague. 🗂️", cta: { label: "Open My Files", href: "/dashboard/my-files" } },
  { text: "Tip: you can change your avatar from the ✎ next to your name. 🧑‍🚀", cta: { label: "My Profile", href: "/dashboard/profile" } },
  { text: "Tip: every agent has its own planet in the Apex Universe. 🌌", cta: { label: "Take me there", href: "/dashboard/universe" } },
];

const ACTIONS = ["pacman", "wave", "joke", "spin", "heart", "dance", "scan", "jump", "party", "tip", "time", "lap", "universe"];

function shuffle(a) { const b = a.slice(); for (let i = b.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [b[i], b[j]] = [b[j], b[i]]; } return b; }
const pick = a => a[Math.floor(Math.random() * a.length)];

// R2-D2 style chirps (Web Audio) — only after a click, and only if sounds are on.
let audioCtx = null;
function chirp(kind = "happy") {
  try { if (localStorage.getItem(SOUND_KEY) === "off") return; } catch {}
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;
  audioCtx = audioCtx || new AC();
  if (audioCtx.state === "suspended") audioCtx.resume();
  const ctx = audioCtx;
  let t = ctx.currentTime + 0.01;
  const n = kind === "sleepy" ? 2 : 3 + Math.floor(Math.random() * 3);
  for (let i = 0; i < n; i++) {
    const o = ctx.createOscillator(); o.type = i % 2 ? "triangle" : "sine";
    const g = ctx.createGain();
    const f0 = kind === "sleepy" ? 420 - i * 80 : 700 + Math.random() * 1500;
    const f1 = kind === "sleepy" ? f0 * 0.7 : f0 * (Math.random() < 0.5 ? 1.6 : 0.6);
    const d = 0.05 + Math.random() * 0.07;
    o.frequency.setValueAtTime(f0, t); o.frequency.exponentialRampToValueAtTime(f1, t + d);
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.05, t + 0.008); g.gain.exponentialRampToValueAtTime(0.0001, t + d);
    o.connect(g); g.connect(ctx.destination); o.start(t); o.stop(t + d + 0.02);
    t += d + 0.02;
  }
}

export default function ApexBuddy({ name }) {
  const router = useRouter();
  const pathname = usePathname();
  const stageRef = useRef(null);
  const wrapRef = useRef(null);
  const flierRef = useRef(null);
  const engineRef = useRef(null);
  const queueRef = useRef([]);
  const busyRef = useRef(false);
  const idleRef = useRef(0);
  const sleepingRef = useRef(false);
  const bubbleTimer = useRef(null);
  const [hidden, setHidden] = useState(false);
  const [ready, setReady] = useState(false);
  const [pos, setPos] = useState({ x: 22, y: 96 }); // right / bottom offsets in px
  const [bubble, setBubble] = useState(null);       // { text, cta }
  const [hover, setHover] = useState(false);
  const [sleeping, setSleeping] = useState(false);
  const [small, setSmall] = useState(false);
  const firstName = (name || "").split(/[\s@.]/)[0] || "there";
  const nice = firstName.charAt(0).toUpperCase() + firstName.slice(1);

  // restore position / hidden state
  useEffect(() => {
    try {
      const p = JSON.parse(localStorage.getItem(POS_KEY) || "null");
      if (p && typeof p.x === "number") setPos(p); // eslint-disable-line react-hooks/set-state-in-effect
      setHidden(localStorage.getItem(HIDE_KEY) === "1");
    } catch {}
    const mq = window.matchMedia("(max-width: 640px)");
    const onMq = () => setSmall(mq.matches);
    onMq(); mq.addEventListener("change", onMq);
    return () => mq.removeEventListener("change", onMq);
  }, []);

  // boot the pixel robot
  useEffect(() => {
    if (hidden || !stageRef.current) return;
    let disposed = false;
    import("./pixelBuddy").then(({ createBuddy }) => {
      if (disposed || !stageRef.current) return;
      engineRef.current = createBuddy(stageRef.current);
      setReady(true);
    });
    return () => { disposed = true; engineRef.current?.dispose(); engineRef.current = null; setReady(false); };
  }, [hidden]);

  function say(text, cta, ms) {
    clearTimeout(bubbleTimer.current);
    setBubble({ text, cta });
    bubbleTimer.current = setTimeout(() => setBubble(null), ms || Math.max(3200, text.length * 60));
  }

  // first greeting of the session
  useEffect(() => {
    if (!ready) return;
    let greeted = false;
    // once a day, not once per tab — new tabs were re-greeting over the page
    const today = new Date().toDateString();
    try { greeted = localStorage.getItem(GREET_KEY) === today; localStorage.setItem(GREET_KEY, today); } catch {}
    if (greeted) return;
    const tm = setTimeout(() => {
      engineRef.current?.play("wave");
      say(`Hi ${nice}! I'm APEX, your RP Tech buddy 🛰️ Click me anytime!`);
    }, 1400);
    return () => clearTimeout(tm);
  }, [ready]); // eslint-disable-line react-hooks/exhaustive-deps

  // eyes follow the cursor anywhere on the page; fall asleep when idle
  useEffect(() => {
    if (hidden) return;
    const onMove = e => {
      const el = wrapRef.current; if (!el || !engineRef.current) return;
      const r = el.getBoundingClientRect();
      engineRef.current.look((e.clientX - (r.left + r.width / 2)) / 450, (e.clientY - (r.top + r.height / 2)) / 450);
    };
    const onAny = () => { idleRef.current = Date.now(); };
    onAny();
    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerdown", onAny, { passive: true });
    window.addEventListener("keydown", onAny);
    const iv = setInterval(() => {
      if (!sleepingRef.current && Date.now() - idleRef.current > SLEEP_AFTER_MS && !busyRef.current) {
        sleepingRef.current = true; setSleeping(true);
        engineRef.current?.play("yawn");
        setTimeout(() => engineRef.current?.setSleeping(true), 2000);
      }
    }, 5000);
    return () => { window.removeEventListener("pointermove", onMove); window.removeEventListener("pointerdown", onAny); window.removeEventListener("keydown", onAny); clearInterval(iv); };
  }, [hidden]);

  function burst(kind) {
    const wrap = wrapRef.current; if (!wrap) return;
    const r = wrap.getBoundingClientRect();
    const layer = document.createElement("div");
    layer.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:46";
    document.body.appendChild(layer);
    const cx = r.left + r.width / 2, cy = r.top + r.height * 0.35;
    const colors = ["#34d399", "#a7f3d0", "#fbbf24", "#7dd3fc", "#f9a8d4", "#ffffff"];
    const N = kind === "notes" ? 7 : 44;
    for (let i = 0; i < N; i++) {
      const s = document.createElement("span");
      if (kind === "notes") {
        s.textContent = pick(["♪", "♫", "♬"]);
        s.style.cssText = `position:absolute;left:${cx}px;top:${cy}px;font-size:${16 + Math.random() * 10}px;color:${pick(colors)};text-shadow:0 0 8px rgba(52,211,153,.6)`;
        s.animate([{ transform: "translate(-50%,-50%)", opacity: 0 }, { opacity: 1, offset: 0.2 }, { transform: `translate(${(Math.random() - 0.5) * 140}px, ${-90 - Math.random() * 80}px) rotate(${(Math.random() - 0.5) * 60}deg)`, opacity: 0 }], { duration: 1600 + Math.random() * 700, delay: i * 180, easing: "cubic-bezier(.2,.8,.2,1)", fill: "both" });
      } else {
        const w = 6 + Math.random() * 6;
        s.style.cssText = `position:absolute;left:${cx}px;top:${cy}px;width:${w}px;height:${w * 0.45}px;border-radius:2px;background:${pick(colors)}`;
        const a = Math.random() * Math.PI * 2, v = 120 + Math.random() * 220;
        s.animate([
          { transform: "translate(-50%,-50%) rotate(0deg)", opacity: 1 },
          { transform: `translate(${Math.cos(a) * v}px, ${Math.sin(a) * v - 80}px) rotate(${Math.random() * 720}deg)`, opacity: 1, offset: 0.55 },
          { transform: `translate(${Math.cos(a) * v * 1.2}px, ${Math.sin(a) * v + 160}px) rotate(${Math.random() * 1080}deg)`, opacity: 0 },
        ], { duration: 1500 + Math.random() * 600, easing: "cubic-bezier(.15,.7,.3,1)", fill: "both" });
      }
      layer.appendChild(s);
    }
    setTimeout(() => layer.remove(), 3200);
  }

  function lap() {
    const el = flierRef.current; if (!el) return 0;
    const w = window.innerWidth, h = window.innerHeight;
    const dir = pos.x < w / 2 ? -1 : 1; // fly toward the open side of the screen
    const kf = [
      { transform: "translate3d(0,0,0) rotate(0deg)" },
      { transform: `translate3d(${dir * -w * 0.42}px, ${-h * 0.42}px, 0) rotate(${dir * -12}deg)`, offset: 0.3 },
      { transform: `translate3d(${dir * -w * 0.7}px, ${-h * 0.12}px, 0) rotate(${dir * 10}deg)`, offset: 0.55 },
      { transform: `translate3d(${dir * -w * 0.3}px, ${-h * 0.06}px, 0) rotate(${dir * -6}deg)`, offset: 0.8 },
      { transform: "translate3d(0,0,0) rotate(0deg)" },
    ];
    el.animate(kf, { duration: 3400, easing: "cubic-bezier(.45,0,.25,1)" });
    return 3.4;
  }

  // Pac-Man run: a trail of pellets appears, APEX chomps along it and comes back.
  function pacRun(eng) {
    const el = flierRef.current, wrap = wrapRef.current; if (!el || !wrap) return 0;
    const r = wrap.getBoundingClientRect();
    const dir = r.left + r.width / 2 < window.innerWidth / 2 ? 1 : -1; // run toward the open side
    const dist = Math.min(window.innerWidth * 0.55, 620);
    const outT = 2.6, backT = 1.5;
    const layer = document.createElement("div");
    layer.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:44";
    document.body.appendChild(layer);
    const y = Math.round(r.top + r.height * 0.53), x0 = r.left + r.width / 2, step = 30;
    const n = Math.floor((dist - 20) / step);
    for (let i = 1; i <= n; i++) {
      const big = i === n;
      const d = document.createElement("span");
      const s = big ? 14 : 6;
      d.style.cssText = `position:absolute;left:${Math.round(x0 + dir * i * step - s / 2)}px;top:${y - s / 2}px;width:${s}px;height:${s}px;background:${big ? "#fbbf24" : "#a7f3d0"};box-shadow:0 0 10px ${big ? "rgba(251,191,36,.8)" : "rgba(110,231,183,.7)"};${big ? "border-radius:3px;" : ""}`;
      d.animate([{ opacity: 0, transform: "scale(0)" }, { opacity: 1, transform: "scale(1)" }], { duration: 220, delay: i * 25, fill: "both" });
      layer.appendChild(d);
      // eaten when the mouth (front edge of the disc) reaches it
      const tEat = (((i * step) - r.width * 0.3) / dist) * outT * 1000;
      setTimeout(() => { d.remove(); if (big) { chirp("happy"); say("Waka waka! 🟡 Power pellet!"); } }, Math.max(150, tEat));
    }
    eng.play("chomp", { dir, outT, backT });
    el.animate([
      { transform: "translate3d(0,0,0)" },
      { transform: `translate3d(${dir * dist}px,0,0)`, offset: outT / (outT + backT) },
      { transform: "translate3d(0,0,0)" },
    ], { duration: (outT + backT) * 1000, easing: "linear" });
    setTimeout(() => layer.remove(), (outT + backT) * 1000 + 200);
    return outT + backT;
  }

  function doAction() {
    const eng = engineRef.current; if (!eng) return;
    idleRef.current = Date.now();
    if (sleepingRef.current) {
      sleepingRef.current = false; setSleeping(false);
      eng.setSleeping(false); eng.play("jump"); chirp("happy");
      say("Huh?! I'm up, I'm up! 😳");
      return;
    }
    if (busyRef.current) return;
    if (!queueRef.current.length) queueRef.current = shuffle(ACTIONS.filter(a => !(a === "universe" && pathname === "/dashboard/universe")));
    const act = queueRef.current.shift();
    let dur = 2;
    chirp(act === "heart" ? "happy" : "chat");
    switch (act) {
      case "wave": dur = eng.play("wave"); say(pick([`Hey ${nice}! 👋`, `Namaste ${nice}! 🙏`, `Hello hello, ${nice}! 👋`])); break;
      case "joke": dur = eng.play("nod"); say(pick(JOKES), null, 6500); break;
      case "spin": dur = eng.play("spin"); say("Wheeee! 🌀"); break;
      case "heart": dur = eng.play("heart"); say("I ❤️ RP Tech!"); break;
      case "dance": dur = eng.play("dance"); burst("notes"); say("🎵 Targets met? Let's dance! 🕺"); break;
      case "scan": dur = eng.play("scan"); say("Scanning the RP Tech universe… 📡"); setTimeout(() => say("All systems green ✅"), 2400); break;
      case "jump": dur = eng.play("jump"); say("Boost! 🚀"); break;
      case "party": dur = eng.play("flip"); burst("confetti"); say("🎉 Party mode!"); break;
      case "tip": { dur = eng.play("think"); const t = pick(TIPS); say(t.text, pathname === t.cta.href ? null : t.cta, 7000); break; }
      case "time": {
        dur = eng.play("nod");
        const d = new Date(), hh = d.getHours();
        const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        say(hh < 11 ? `It's ${time} — fresh start, let's crush it! ☀️` : hh < 16 ? `It's ${time} — chai break? ☕` : hh < 19 ? `It's ${time} — final push for the day! 💪` : `It's ${time} — don't stay too late! 🌙`);
        break;
      }
      case "pacman": dur = pacRun(eng); say("Waka waka waka… 👾"); break;
      case "lap": { eng.play("spin"); dur = lap(); say("Brb — quick lap around the screen! 🛰️"); break; }
      case "universe": dur = eng.play("wave"); say("Want to fly through the Apex Universe? 🌌", { label: "Take me there", href: "/dashboard/universe" }, 6000); break;
      default: break;
    }
    busyRef.current = true;
    setTimeout(() => { busyRef.current = false; }, Math.max(700, dur * 1000 - 200));
  }

  // drag to move; a tap without movement is a click
  const drag = useRef(null);
  function onPointerDown(e) {
    if (e.button !== 0) return;
    drag.current = { sx: e.clientX, sy: e.clientY, x: pos.x, y: pos.y, moved: false };
    e.currentTarget.setPointerCapture?.(e.pointerId);
  }
  function onPointerMove(e) {
    const d = drag.current; if (!d) return;
    const dx = e.clientX - d.sx, dy = e.clientY - d.sy;
    if (!d.moved && Math.hypot(dx, dy) < 6) return;
    d.moved = true;
    const box = wrapRef.current?.getBoundingClientRect();
    const bw = box?.width || 150, bh = box?.height || 170;
    setPos({
      x: Math.max(4, Math.min(window.innerWidth - bw - 4, d.x - dx)),
      y: Math.max(4, Math.min(window.innerHeight - bh - 4, d.y - dy)),
    });
  }
  function onPointerUp() {
    const d = drag.current; drag.current = null;
    if (!d) return;
    if (d.moved) { try { localStorage.setItem(POS_KEY, JSON.stringify(pos)); } catch {} return; }
    try { localStorage.setItem(HINT_KEY, "1"); } catch {}
    doAction();
  }

  function onEnter() {
    setHover(true); engineRef.current?.setHover(true);
    let hinted = false; try { hinted = localStorage.getItem(HINT_KEY) === "1"; } catch {}
    if (!hinted && !bubble) say("Click me! ✨", null, 2200);
  }
  function onLeave() { setHover(false); engineRef.current?.setHover(false); }

  function tuckAway(e) {
    e.stopPropagation();
    setHidden(true); setBubble(null);
    try { localStorage.setItem(HIDE_KEY, "1"); } catch {}
  }
  function bringBack() {
    setHidden(false);
    try { localStorage.setItem(HIDE_KEY, "0"); } catch {}
    setTimeout(() => { engineRef.current?.play("wave"); say("I'm back! Missed me? 😄"); }, 1200);
  }

  // phones: smaller robot so it hides less of the page
  const size = small ? { w: 76, h: 87 } : { w: 150, h: 172 };
  // the bubble grows leftward from the robot unless that would run off the left edge
  const nearLeftEdge = typeof window !== "undefined" &&
    window.innerWidth - pos.x - 24 < Math.min(260, window.innerWidth - 24);

  if (hidden) {
    return (
      <button onClick={bringBack} className="apex-buddy-tab" title="Bring back APEX buddy" aria-label="Bring back APEX buddy">
        <span aria-hidden="true">🛰️</span> APEX
        <style>{`
          .apex-buddy-tab{position:fixed;right:0;bottom:120px;z-index:45;display:flex;align-items:center;gap:6px;padding:8px 12px 8px 10px;
            border-radius:12px 0 0 12px;border:1px solid rgba(110,231,183,.35);border-right:none;background:rgba(5,24,17,.82);
            color:#a7f3d0;font:700 11px Poppins,system-ui,sans-serif;letter-spacing:.12em;cursor:pointer;backdrop-filter:blur(10px);
            box-shadow:0 6px 24px rgba(0,0,0,.35);transition:padding .2s, background .2s}
          .apex-buddy-tab:hover{padding-right:18px;background:rgba(10,40,28,.92)}
        `}</style>
      </button>
    );
  }

  return (
    <div ref={wrapRef} className="apex-buddy" style={{ right: pos.x, bottom: pos.y, width: size.w, height: size.h }}
      onMouseEnter={onEnter} onMouseLeave={onLeave}>
      <style>{`
        .apex-buddy{position:fixed;z-index:45;user-select:none;-webkit-user-select:none;touch-action:none}
        .apex-buddy-flier{position:absolute;inset:0;will-change:transform}
        .apex-buddy-stage{position:absolute;inset:0;cursor:pointer;filter:drop-shadow(0 0 12px rgba(16,185,129,.35)) drop-shadow(0 8px 14px rgba(0,0,0,.4))}
        .apex-buddy-shadow{position:absolute;left:50%;bottom:2px;width:46%;height:10px;transform:translateX(-50%);border-radius:50%;
          background:radial-gradient(ellipse,rgba(16,185,129,.35),transparent 70%);animation:apexBuddyShadow 3.1s ease-in-out infinite}
        @keyframes apexBuddyShadow{0%,100%{transform:translateX(-50%) scale(1);opacity:.8}50%{transform:translateX(-50%) scale(.82);opacity:.5}}
        .apex-buddy-close{position:absolute;top:2px;right:2px;width:24px;height:24px;border-radius:50%;border:1px solid rgba(255,255,255,.18);
          background:rgba(5,24,17,.85);color:rgba(236,253,245,.8);font:600 14px/1 system-ui;cursor:pointer;display:flex;align-items:center;justify-content:center;
          opacity:0;transform:scale(.8);transition:opacity .18s, transform .18s;z-index:2}
        .apex-buddy:hover .apex-buddy-close,.apex-buddy-close:focus-visible{opacity:1;transform:none}
        .apex-buddy-bubble{position:absolute;bottom:calc(100% - 6px);max-width:min(260px, calc(100vw - 24px));width:max-content;padding:11px 14px;border-radius:16px;
          background:rgba(6,26,19,.94);border:1px solid rgba(110,231,183,.35);color:#ecfdf5;font:500 12.5px/1.5 Poppins,system-ui,sans-serif;
          box-shadow:0 12px 34px rgba(0,0,0,.45), 0 0 0 1px rgba(255,255,255,.03) inset;backdrop-filter:blur(12px);
          animation:apexBubbleIn .32s cubic-bezier(.2,1.3,.4,1) both;pointer-events:auto}
        .apex-buddy-bubble.r{right:24px;border-bottom-right-radius:4px}
        .apex-buddy-bubble.l{left:24px;border-bottom-left-radius:4px}
        .apex-buddy-bubble a,.apex-buddy-bubble button{display:inline-flex;margin-top:8px;padding:5px 11px;border-radius:99px;border:none;cursor:pointer;
          background:linear-gradient(135deg,#10b981,#047857);color:#fff;font:600 11.5px Poppins,system-ui,sans-serif;text-decoration:none}
        @keyframes apexBubbleIn{from{opacity:0;transform:translateY(8px) scale(.92)}to{opacity:1;transform:none}}
        .apex-buddy-z{position:absolute;top:8px;right:22px;color:#a7f3d0;font:700 14px Poppins,system-ui;pointer-events:none;text-shadow:0 0 8px rgba(52,211,153,.6)}
        .apex-buddy-z span{position:absolute;animation:apexZ 2.6s ease-in infinite;opacity:0}
        .apex-buddy-z span:nth-child(2){animation-delay:.85s;font-size:11px}
        .apex-buddy-z span:nth-child(3){animation-delay:1.7s;font-size:9px}
        @keyframes apexZ{0%{transform:translate(0,0);opacity:0}20%{opacity:1}100%{transform:translate(18px,-36px);opacity:0}}
        @media (prefers-reduced-motion: reduce){.apex-buddy-shadow,.apex-buddy-z span{animation:none}}
      `}</style>
      <div ref={flierRef} className="apex-buddy-flier">
        <div className="apex-buddy-shadow" />
        <div ref={stageRef} className="apex-buddy-stage" role="button" tabIndex={0} aria-label="APEX buddy — click for something fun"
          onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}
          onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); doAction(); } }} />
        {sleeping && <div className="apex-buddy-z" aria-hidden="true"><span>Z</span><span>z</span><span>z</span></div>}
        {bubble && (
          <div className={`apex-buddy-bubble ${nearLeftEdge ? "l" : "r"}`} role="status" aria-live="polite">
            {bubble.text}
            {bubble.cta && (
              <div>
                <button onClick={e => { e.stopPropagation(); setBubble(null); router.push(bubble.cta.href); }}>{bubble.cta.label} →</button>
              </div>
            )}
          </div>
        )}
      </div>
      {hover && <button className="apex-buddy-close" onClick={tuckAway} title="Tuck APEX away" aria-label="Tuck APEX away">×</button>}
    </div>
  );
}
