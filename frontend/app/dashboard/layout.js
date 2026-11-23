"use client";
import { useState, useEffect, useLayoutEffect, useRef, useCallback, Suspense } from "react";
import { useSession, signOut } from "next-auth/react";
import { usePathname, useRouter } from "next/navigation";
import { ExtractionProvider, usePDFExtractor } from "./ExtractionContext";
import { canOpen, PAGE_NAMES } from "@/lib/pageAccess";
import { AgentAvatar, Icon, agentShortName, agentTagline } from "@/lib/agentUi";
import Planet from "@/components/Planet";
import { UserAvatar } from "@/components/Avatar";
import AvatarPicker from "@/components/AvatarPicker";
// import ApexBuddy from "@/components/buddy/ApexBuddy"; // buddy off for now, will come back
import { hueForPath, themeVars, THEME_VAR_NAMES, APEX_HUE } from "@/lib/planetThemes";
import { canViewRequestLogs } from "@/lib/requestLogViewers";
import { canUseUtilities } from "@/lib/utilityViewers";

const VIDEO_SRC =
  "https://d8j0ntlcm91z4.cloudfront.net/user_38xzZboKViGWJOttwIXH07lWA1P/hf_20260315_073750_51473149-4350-4920-ae24-c8214286f323.mp4";

const RPTechLogo = ({ size = 32 }) => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 520 150" width={size * (520 / 150)} height={size} role="img">
    <defs>
      <linearGradient id="rpGradient" x1="0%" y1="0%" x2="100%" y2="100%">
        <stop offset="0%" stopColor="#b12a8f" />
        <stop offset="100%" stopColor="#92278f" />
      </linearGradient>
      <linearGradient id="ribbonGradient" x1="0%" y1="0%" x2="100%" y2="100%">
        <stop offset="0%" stopColor="#6d2a84" />
        <stop offset="100%" stopColor="#c1268f" />
      </linearGradient>
    </defs>
    <g fontFamily="'Segoe UI', Arial, sans-serif" fontWeight="700">
      <text x="16" y="104" fontSize="92" fill="url(#rpGradient)">RP</text>
    </g>
    <g fontFamily="'Segoe UI', Arial, sans-serif" fontWeight="300">
      <text x="156" y="104" fontSize="92" fill="white" opacity="0.5">tech</text>
    </g>
    <path d="M406 54 L492 54 L468 78 L406 54 Z" fill="#5b2676" />
    <path d="M420 94 C454 72, 481 68, 501 55 L495 94 C470 108, 444 120, 416 135 C420 117, 422 105, 420 94 Z" fill="url(#ribbonGradient)" />
  </svg>
);

const navItems = [
  { label: "Apex Universe", sub: "Every feature, orbiting Apex", icon: "globe", path: "/dashboard/universe" },
  { label: "APEX AI Assistant", sub: "General chat · SAP data · Write", icon: "sparkles", path: "/dashboard" },
  { label: "Sales Intelligence", sub: "Track sales and data insights", icon: "chart", path: "/dashboard/sales" },
];

const ADMIN_ROLES = new Set(["admin", "developer", "tester"]);


const toolItems = [
  { label: "My Files", sub: "Personal files · Projects · AI search", icon: "folder", path: "/dashboard/my-files" },
  { label: "PDF Extractor", sub: "AI extraction from any PDF to Excel", icon: "file", path: "/dashboard/invoice-extractor" },
  { label: "Inventory Hub", sub: "AutoStock · InventIQ · LiveStock — unified", icon: "boxes", path: "/dashboard/po-tracker" },
];

// Utilities — only for the people in lib/utilityViewers.js
const utilityItems = [
  { label: "Parquet Converter", sub: "CSV/Excel/JSON → Parquet", icon: "database", path: "/dashboard/parquet-converter" },
];

// Agents shown directly in the side menu; the rest are on the Agents page.
const SIDEBAR_AGENT_LIMIT = 5;
const NAV_COLLAPSED_KEY = "apex_nav_collapsed";

function NavSection({ title, count, collapsed, onToggle, action, children }) {
  return (
    <div className="mt-4">
      <div className="flex items-center gap-1 px-3 pb-1">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={!collapsed}
          className="flex flex-1 items-center gap-1.5 text-left text-[10px] font-semibold uppercase tracking-[0.12em] text-white/40 hover:text-white/70"
        >
          <span>{title}</span>
          {count > 0 && <span className="rounded-full bg-white/10 px-1.5 text-[9px] text-white/60">{count}</span>}
          <Icon name="chevron" size={12} style={{ transition: "transform .15s", transform: collapsed ? "rotate(-90deg)" : "none" }} />
        </button>
        {action}
      </div>
      {!collapsed && <div className="flex flex-col gap-0.5">{children}</div>}
    </div>
  );
}

function NavRow({ active, onClick, title, leading, label, badge }) {
  return (
    <div
      role="link"
      tabIndex={0}
      title={title}
      onClick={onClick}
      onKeyDown={e => { if (e.key === "Enter") onClick(); }}
      className={`nav-item${active ? " active" : ""}`}
    >
      {leading}
      <p className={`min-w-0 flex-1 truncate text-[13px] text-inherit ${active ? "font-semibold" : "font-medium"}`}>{label}</p>
      {badge}
    </div>
  );
}

const Pill = ({ color, children }) => (
  <span className={`shrink-0 rounded-full px-1.5 py-px text-[9px] font-bold text-white ${color}`}>{children}</span>
);

function getGreeting() {
  const h = new Date().getHours();
  if (h < 12) return "Good morning";
  if (h < 17) return "Good afternoon";
  return "Good evening";
}

function DashboardLayoutInner({ children }) {
  const { data: session, status } = useSession();
  const pathname = usePathname();
  const router = useRouter();
  // Collapsed side-menu sections, remembered per browser.
  // (the menu only renders after the session loads, so reading storage here can't mismatch SSR)
  const [collapsed, setCollapsed] = useState(() => {
    try { return JSON.parse(localStorage.getItem(NAV_COLLAPSED_KEY) || "{}"); } catch { return {}; }
  });
  const toggleSection = key => setCollapsed(prev => {
    const next = { ...prev, [key]: !prev[key] };
    try { localStorage.setItem(NAV_COLLAPSED_KEY, JSON.stringify(next)); } catch {}
    return next;
  });
  // Every team agent this user may use (GET /api/agents: agent's team + admins) gets its
  // own entry under Agents, whatever its placement.
  const [agents, setAgents] = useState([]);
  const [access, setAccess] = useState(null);
  const [deniedPage, setDeniedPage] = useState("");
  const [mobileOpen, setMobileOpen] = useState(false);
  const [avatarOpen, setAvatarOpen] = useState(false);
  // Apex Universe is full-screen: sidebar + header slide away, ☰ on the page reopens the menu
  const immersive = pathname === "/dashboard/universe";
  const userRole = session?.user?.role || "employee";
  const isAdminRole = ADMIN_ROLES.has(userRole);
  const [pendingApprovals, setPendingApprovals] = useState(0);
  const navRef = useRef(null);
  const [navMore, setNavMore] = useState(false);
  const checkNavMore = useCallback(() => {
    const n = navRef.current;
    if (n) setNavMore(n.scrollHeight - n.scrollTop - n.clientHeight > 4);
  }, []);
  const { phase, progress, rows } = usePDFExtractor() || {};

  useEffect(() => {
    if (status === "unauthenticated") router.push("/");
  }, [status]);

  // Poll pending-approval count for admins only, so they see new registration
  // requests without having to open the Admin page first.
  useEffect(() => {
    if (!isAdminRole) return;
    let cancelled = false;
    const load = () => fetch("/api/admin/notifications/count", { cache: "no-store" })
      .then(r => r.json()).then(d => { if (!cancelled) setPendingApprovals(d.unread_count || 0); })
      .catch(() => {});
    load();
    const iv = setInterval(load, 30000);
    return () => { cancelled = true; clearInterval(iv); };
  }, [isAdminRole]);

  // Approvals (actions agents proposed): shown to admins and to anyone with an
  // agent, with the number waiting for a decision.
  const [agentApprovals, setAgentApprovals] = useState({ show: false, pending: 0 });
  useEffect(() => {
    if (status !== "authenticated") return;
    let cancelled = false;
    const load = async () => {
      try {
        const [ag, ap, acc] = await Promise.all([
          fetch("/api/agents", { cache: "no-store" }).then(r => r.json()),
          fetch("/api/agents/approvals?status=pending", { cache: "no-store" }).then(r => r.json()),
          fetch("/api/access/me", { cache: "no-store" }).then(r => (r.ok ? r.json() : null)).catch(() => null),
        ]);
        if (!cancelled && acc) setAccess(acc);
        const pending = (ap.approvals || []).filter(a => a.can_decide).length;
        if (!cancelled) setAgentApprovals({ show: isAdminRole || (ag.agents || []).length > 0 || pending > 0, pending });
        if (!cancelled) setAgents(ag.agents || []);
      } catch {}
    };
    load();
    const iv = setInterval(load, 60000);
    return () => { cancelled = true; clearInterval(iv); };
  }, [status, isAdminRole]);
  // Middleware sends a user who opens a page they don't have to /dashboard?access=denied&page=<id>
  useEffect(() => {
    try {
      const q = new URLSearchParams(window.location.search);
      if (q.get("access") === "denied") setDeniedPage(q.get("page") || "page");
    } catch {}
  }, [pathname]);
  // re-check after anything that changes the menu's height
  useEffect(() => {
    checkNavMore();
    window.addEventListener("resize", checkNavMore);
    return () => window.removeEventListener("resize", checkNavMore);
  }, [checkNavMore, status, collapsed, agents, agentApprovals.show, pathname, mobileOpen]);

  useEffect(() => {
    const open = () => setMobileOpen(true);
    window.addEventListener("apex:open-nav", open);
    return () => window.removeEventListener("apex:open-nav", open);
  }, []);

  // Close the mobile drawer on navigation
  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  // Each page takes the colour of its Universe planet (accents via the --pa* variables, and
  // the backdrop planet). Set on <html> so portals and modals follow too.
  const pageHue = immersive ? null : hueForPath(pathname);
  useLayoutEffect(() => {
    const root = document.documentElement.style;
    if (pageHue == null) THEME_VAR_NAMES.forEach(k => root.removeProperty(k));
    else Object.entries(themeVars(pageHue)).forEach(([k, v]) => root.setProperty(k, v));
  }, [pageHue]);

  // Landing from the Universe: the overlay closes over the flight, survives the route change,
  // then opens like an iris onto the new page once it has mounted.
  const [warp, setWarp] = useState(null); // { label, icon, stage: "in" | "out" }
  useEffect(() => {
    const onWarp = e => setWarp({ ...(e.detail || {}), stage: "in" });
    window.addEventListener("apex:warp", onWarp);
    return () => window.removeEventListener("apex:warp", onWarp);
  }, []);
  const warpStage = warp?.stage;
  useEffect(() => {
    if (warpStage === "in" && !immersive) {
      let raf = requestAnimationFrame(() => { raf = requestAnimationFrame(() => setWarp(w => w && { ...w, stage: "out" })); });
      return () => cancelAnimationFrame(raf);
    }
    if (warpStage === "out") {
      const t = setTimeout(() => setWarp(null), 1100);
      return () => clearTimeout(t);
    }
    if (warpStage === "in") {
      const t = setTimeout(() => setWarp(null), 9000); // navigation never happened
      return () => clearTimeout(t);
    }
  }, [warpStage, immersive]);

  if (status === "loading" || !session) return (
    <div className="flex min-h-[100dvh] items-center justify-center bg-black">
      <div className="text-center text-[13px] text-white">Loading...</div>
    </div>
  );

  const displayName = session.user?.name || session.user?.email?.split("@")[0] || "User";

  return (
    <div className="relative h-[100dvh] overflow-hidden font-[Poppins,system-ui,sans-serif]">
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600&display=swap');
        @keyframes spin { to { transform: rotate(360deg); } }
        @keyframes pulseDot { 0%,100%{opacity:1;transform:scale(1)} 50%{opacity:.5;transform:scale(.75)} }

        .liquid-glass {
          background: rgba(255,255,255,0.01);
          backdrop-filter: blur(4px);
          -webkit-backdrop-filter: blur(4px);
          box-shadow: inset 0 1px 1px rgba(255,255,255,0.1);
          position: relative;
          overflow: hidden;
        }
        .liquid-glass::before {
          content: "";
          position: absolute; inset: 0; border-radius: inherit; padding: 1.4px;
          background: linear-gradient(180deg, rgba(255,255,255,0.45) 0%, rgba(255,255,255,0.15) 20%, transparent 40%, transparent 60%, rgba(255,255,255,0.15) 80%, rgba(255,255,255,0.45) 100%);
          -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
          -webkit-mask-composite: xor; mask-composite: exclude;
          pointer-events: none;
        }
        .liquid-glass-strong {
          background: rgba(0,0,0,0.35);
          backdrop-filter: blur(50px);
          -webkit-backdrop-filter: blur(50px);
          box-shadow: 4px 4px 4px rgba(0,0,0,0.15), inset 0 1px 1px rgba(255,255,255,0.12);
        }
        .liquid-glass-strong::before {
          content: "";
          position: absolute; inset: 0; border-radius: inherit; padding: 1.4px;
          background: linear-gradient(180deg, rgba(255,255,255,0.4) 0%, rgba(255,255,255,0.1) 20%, transparent 40%, transparent 60%, rgba(255,255,255,0.1) 80%, rgba(255,255,255,0.4) 100%);
          -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
          -webkit-mask-composite: xor; mask-composite: exclude;
          pointer-events: none;
        }
        .apex-main-content { transition: margin-left .5s cubic-bezier(.2,.8,.2,1); }
        .apex-page-enter { animation: apexPageIn .38s cubic-bezier(.2,.8,.2,1) both; }
        @keyframes apexPageIn { from { opacity: 0; transform: translate3d(0, 10px, 0); } to { opacity: 1; transform: none; } }
        .apex-bg-video { transform-origin: 70% 85%; animation: apexDrift 46s ease-in-out infinite alternate; will-change: transform; }
        @keyframes apexDrift { from { transform: scale(1.02) translate3d(0, 0, 0); } to { transform: scale(1.09) translate3d(-1.2%, -0.8%, 0); } }
        @media (prefers-reduced-motion: reduce) { .apex-page-enter, .apex-bg-video { animation: none; } }
        @property --apex-iris { syntax: "<percentage>"; inherits: true; initial-value: 0%; }
        .apex-warp { position: fixed; inset: 0; z-index: 100; pointer-events: none; overflow: hidden; }
        .apex-warp.is-in { pointer-events: auto; }
        .apex-warp-bg { position: absolute; inset: 0;
          background: radial-gradient(circle at center, hsl(var(--wh) 100% 96% / .98) 0%, hsl(var(--wh) 80% 74% / .95) 14%, hsl(var(--wh) 84% 42% / .92) 30%, hsl(var(--wh) 88% 13% / .98) 58%, hsl(var(--wh) 80% 3%) 88%);
          animation: apexWarpIn 2.1s cubic-bezier(.75,0,.85,.2) both; }
        @keyframes apexWarpIn { 0%, 50% { opacity: 0; transform: scale(1.8); } 100% { opacity: 1; transform: scale(1); } }
        .apex-warp-ring { position: absolute; left: 50%; top: 50%; width: 40vmin; height: 40vmin; margin: -20vmin 0 0 -20vmin; border-radius: 50%;
          border: 2px solid hsl(var(--wh) 90% 92% / .85); box-shadow: 0 0 50px hsl(var(--wh) 69% 58% / .8), inset 0 0 40px hsl(var(--wh) 69% 58% / .5); opacity: 0;
          animation: apexWarpRing 1.3s cubic-bezier(.2,.7,.3,1) both; }
        @keyframes apexWarpRing { from { transform: scale(.15); opacity: .95; } to { transform: scale(4.5); opacity: 0; } }
        .apex-warp-text { position: absolute; left: 0; right: 0; top: 50%; transform: translateY(-50%); text-align: center; animation: apexWarpText 2.1s ease both; }
        @keyframes apexWarpText { 0%, 62% { opacity: 0; letter-spacing: .6em; filter: blur(8px); } 100% { opacity: 1; letter-spacing: .02em; filter: blur(0); } }
        .apex-warp.is-out .apex-warp-bg {
          -webkit-mask: radial-gradient(circle at center, transparent var(--apex-iris), #000 calc(var(--apex-iris) + 10%));
          mask: radial-gradient(circle at center, transparent var(--apex-iris), #000 calc(var(--apex-iris) + 10%));
          animation: apexIris 1s cubic-bezier(.3,.7,.2,1) both; }
        @keyframes apexIris { from { --apex-iris: 0%; } to { --apex-iris: 120%; } }
        .apex-warp.is-out .apex-warp-text { animation: apexWarpTextOut .55s ease-in both; }
        @keyframes apexWarpTextOut { from { opacity: 1; transform: translateY(-50%) scale(1); } to { opacity: 0; transform: translateY(-50%) scale(1.35); filter: blur(6px); } }
        .apex-warp.is-out .apex-page-flash { position: absolute; inset: 0; background: #ecfdf5; animation: apexFlash .45s ease-out both; }
        @keyframes apexFlash { from { opacity: .55; } to { opacity: 0; } }
        @media (prefers-reduced-motion: reduce) { .apex-warp * { animation-duration: .3s !important; } }
        .apex-main-content.apex-immersive { margin-left: 0 !important; }
        .nav-item {
          display: flex; align-items: center; gap: 10px;
          padding: 8px 10px; border-radius: 10px; cursor: pointer;
          border-left: 3px solid transparent; transition: all 0.15s;
          color: rgba(255,255,255,0.7);
        }
        .nav-item:hover { background: rgba(255,255,255,0.08); color: #fff; }
        .nav-item.active {
          background: rgba(var(--pa-rgb),0.15);
          border-left: 3px solid var(--pa);
          color: #fff;
        }
        .nav-scroll { scrollbar-width: thin; scrollbar-color: rgba(255,255,255,0.15) transparent; }
        /* fade the last rows when more menu is hidden below, so it reads as scrollable */
        .nav-scroll.more-below { -webkit-mask-image: linear-gradient(to bottom, #000 calc(100% - 36px), transparent); mask-image: linear-gradient(to bottom, #000 calc(100% - 36px), transparent); }
        .nav-scroll::-webkit-scrollbar { width: 6px; }
        .nav-scroll::-webkit-scrollbar-thumb { background: rgba(255,255,255,0.15); border-radius: 3px; }
        .sign-out-btn {
          width: 100%; height: 32px;
          background: rgba(255,255,255,0.06);
          border: 1px solid rgba(255,255,255,0.12);
          border-radius: 7px; font-size: 12px; font-weight: 500;
          color: rgba(255,255,255,0.5); cursor: pointer; transition: all 0.15s;
          font-family: 'Poppins', sans-serif;
        }
        .sign-out-btn:hover {
          background: rgba(239,68,68,0.15);
          color: #f87171;
          border-color: rgba(239,68,68,0.3);
        }

        /* Override child page styles for dark mode */
        .dash-content * {
          --app-bg: transparent;
          --app-card: rgba(255,255,255,0.06);
          --app-border: rgba(255,255,255,0.1);
          --app-text: rgba(255,255,255,0.9);
          --app-text-muted: rgba(255,255,255,0.5);
          --app-purple: var(--pa);
          --app-purple-light: rgba(var(--pa-rgb),0.12);
          --app-purple-border: rgba(255,255,255,0.1);
          --app-header-bg: transparent;
          --app-sidebar-bg: transparent;
        }
      `}</style>

      {/* BACKGROUND: production's rotating Apex globe video, recoloured to the page's planet and
          drifting slowly. Kept mounted (just faded out) on the Universe, so landing is instant. */}
      <div className={`fixed inset-0 z-0 overflow-hidden transition-opacity duration-700 ${immersive ? "opacity-0" : "opacity-100"}`}
        style={{ filter: "hue-rotate(var(--pa-shift)) saturate(1.15)", transition: "filter 1s ease, opacity .7s ease" }}>
        <video src={VIDEO_SRC} autoPlay muted loop playsInline preload="auto" className="apex-bg-video h-full w-full object-cover" />
      </div>
      {/* Dark overlay for readability */}
      <div className={`fixed inset-0 z-[1] bg-[radial-gradient(ellipse_at_30%_20%,rgba(0,0,0,0.26),rgba(0,0,0,0.52))] transition-opacity duration-700 ${immersive ? "opacity-0" : "opacity-100"}`} />
      {/* the planet's atmosphere: you are on it, its glow rises from below */}
      <div className={`pointer-events-none fixed inset-0 z-[1] transition-opacity duration-700 ${immersive ? "opacity-0" : "opacity-100"}`}
        style={{ background: "radial-gradient(ellipse 90% 55% at 78% 108%, rgba(var(--pa-l-rgb),0.36), transparent 70%), radial-gradient(ellipse 60% 40% at 8% -8%, rgba(var(--pa-rgb),0.2), transparent 70%)" }} />

      {/* APEX buddy — the little satellite robot companion */}
      {/* <ApexBuddy name={session.user?.name || session.user?.email} /> */}

      {/* landing overlay for flights out of the Universe */}
      {warp && (
        <div className={`apex-warp is-${warp.stage}`} aria-hidden="true" style={{ "--wh": warp.hue ?? APEX_HUE }}>
          <div className="apex-warp-bg" />
          {warp.stage === "in" && <div className="apex-warp-ring" style={{ animationDelay: "1.55s" }} />}
          {warp.stage === "in" && <div className="apex-warp-ring" style={{ animationDelay: "1.8s" }} />}
          {warp.stage === "out" && <div className="apex-warp-ring" />}
          {warp.stage === "out" && <div className="apex-page-flash" />}
          <div className="apex-warp-text">
            <p style={{ margin: 0, fontSize: 12, letterSpacing: "0.4em", color: "hsl(var(--wh) 80% 8% / .7)", fontWeight: 700 }}>LANDING ON</p>
            <p style={{ margin: "6px 0 0", fontSize: "clamp(24px, 4vw, 40px)", fontWeight: 800, color: "hsl(var(--wh) 90% 9%)", whiteSpace: "nowrap" }}>{warp.icon} {warp.label}</p>
          </div>
        </div>
      )}

      {/* MOBILE BACKDROP */}
      {mobileOpen && (
        <div
          onClick={() => setMobileOpen(false)}
          className={`fixed inset-0 bg-black/60 ${immersive ? "z-[40]" : "z-20 md:hidden"}`}
          aria-hidden="true"
        />
      )}

      {/* SIDEBAR — off-canvas drawer under md, pinned above */}
      <div className={`liquid-glass-strong fixed inset-y-0 left-0 flex w-[260px] flex-col border-r border-white/10 pb-4 transition-transform duration-500 ease-out ${immersive ? "z-50" : "z-30 md:translate-x-0"} ${mobileOpen ? "translate-x-0" : "-translate-x-full"}`}>
        {/* Logo */}
        <div className="mb-2 shrink-0 border-b border-white/10 px-4 pt-5 pb-4">
          <div className="flex items-center justify-between gap-2.5">
            <div className="flex cursor-pointer items-center gap-3" onClick={() => router.push("/dashboard/universe")} title="Apex Universe">
              <Planet size={36} speed={20} glow={0.9} ring />
              <div>
                <p className="text-[15px] font-bold tracking-[0.08em] text-white [text-shadow:0_0_12px_rgba(var(--pa-l-rgb),0.55)]">APEX</p>
                <p className="text-[10px] font-medium text-white/40">BY RASHI PERIPHERALS</p>
              </div>
            </div>
            {/* Close drawer — mobile only */}
            <button
              onClick={() => setMobileOpen(false)}
              aria-label="Close navigation"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-white/50 hover:bg-white/10 hover:text-white md:hidden"
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
            </button>
          </div>
        </div>

        {/* Nav */}
        <nav ref={navRef} onScroll={checkNavMore} className={`nav-scroll flex min-h-0 flex-1 flex-col overflow-y-auto px-2.5 py-1${navMore ? " more-below" : ""}`}>
          {/* Workspace */}
          <div className="flex flex-col gap-0.5">
            {navItems.filter(item => canOpen(access, item.path)).map((item) => {
              const active = pathname === item.path || (item.path !== "/dashboard" && pathname.startsWith(item.path))
                || (item.path === "/dashboard" && ["/dashboard/sap-chat", "/dashboard/write", "/dashboard/files-chat"].some(p => pathname.startsWith(p)));
              return (
                <NavRow key={item.path} active={active} title={item.sub} label={item.label}
                  onClick={() => router.push(item.path)}
                  leading={<Icon name={item.icon} size={18} />} />
              );
            })}
          </div>

          {/* Agents — one entry per agent; each has its own page and conversation */}
          {agents.length > 0 && (() => {
            const activeIdx = agents.findIndex(a => pathname === `/dashboard/agents/${a.id}`);
            let shown = agents.slice(0, SIDEBAR_AGENT_LIMIT);
            if (activeIdx >= SIDEBAR_AGENT_LIMIT) shown = [...shown.slice(0, SIDEBAR_AGENT_LIMIT - 1), agents[activeIdx]];
            const hidden = agents.length - shown.length;
            return (
              <NavSection title="Agents" count={agents.length} collapsed={!!collapsed.agents && activeIdx < 0}
                onToggle={() => toggleSection("agents")}
                action={
                  <button type="button" onClick={() => router.push("/dashboard/agents")}
                    className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium hover:bg-white/10 hover:text-white ${pathname === "/dashboard/agents" ? "text-emerald-400" : "text-white/40"}`}>
                    View all
                  </button>
                }>
                {shown.map(a => (
                  <NavRow key={a.id} active={pathname === `/dashboard/agents/${a.id}`}
                    title={agentTagline(a.description)} label={agentShortName(a.name)}
                    onClick={() => router.push(`/dashboard/agents/${a.id}`)}
                    leading={<AgentAvatar agent={a} size={22} radius={6} />} />
                ))}
                {hidden > 0 && (
                  <NavRow active={false} label={`${hidden} more agent${hidden > 1 ? "s" : ""}`}
                    onClick={() => router.push("/dashboard/agents")}
                    leading={<Icon name="grid" size={16} style={{ margin: "0 3px" }} />} />
                )}
              </NavSection>
            );
          })()}

          {/* Tools */}
          {toolItems.some(t => canOpen(access, t.path)) && (
          <NavSection title="Tools" collapsed={!!collapsed.tools && !toolItems.some(t => pathname.startsWith(t.path))}
            onToggle={() => toggleSection("tools")}>
            {toolItems.filter(t => canOpen(access, t.path)).map(item => {
              const isPdf = item.path === "/dashboard/invoice-extractor";
              return (
                <NavRow key={item.path} active={pathname.startsWith(item.path)} title={item.sub} label={item.label}
                  onClick={() => router.push(item.path)}
                  leading={<Icon name={item.icon} size={18} />}
                  badge={isPdf && phase === "extracting" ? <Pill color="bg-emerald-500">{progress}%</Pill>
                    : isPdf && phase === "done" && rows?.length > 0 ? <Pill color="bg-emerald-500">✓ {rows.length}</Pill>
                    : null} />
              );
            })}
          </NavSection>
          )}

          {/* Utilities */}
          {canUseUtilities(session?.user?.email) && (
          <NavSection title="Utilities" collapsed={!!collapsed.utilities && !utilityItems.some(t => pathname.startsWith(t.path))}
            onToggle={() => toggleSection("utilities")}>
            {utilityItems.map(item => (
              <NavRow key={item.path} active={pathname.startsWith(item.path)} title={item.sub} label={item.label}
                onClick={() => router.push(item.path)}
                leading={<Icon name={item.icon} size={18} />} />
            ))}
          </NavSection>
          )}

          {/* Admin */}
          {(isAdminRole || agentApprovals.show) && (
            <NavSection title="Admin"
              collapsed={!!collapsed.admin && !["/dashboard/approvals", "/dashboard/admin", "/dashboard/request-logs"].some(p => pathname.startsWith(p))}
              onToggle={() => toggleSection("admin")}
              action={collapsed.admin && agentApprovals.pending + pendingApprovals > 0
                ? <Pill color="bg-amber-500">{agentApprovals.pending + pendingApprovals}</Pill> : null}>
              {agentApprovals.show && (
                <NavRow active={pathname.startsWith("/dashboard/approvals")} title="Emails & tickets agents prepared"
                  label="Approvals" onClick={() => router.push("/dashboard/approvals")}
                  leading={<Icon name="check" size={18} />}
                  badge={agentApprovals.pending > 0 ? <Pill color="bg-amber-500">{agentApprovals.pending}</Pill> : null} />
              )}
              {isAdminRole && (
                <NavRow active={pathname.startsWith("/dashboard/admin")} title="Approve access requests · manage users"
                  label="Users & access" onClick={() => router.push("/dashboard/admin")}
                  leading={<Icon name="shield" size={18} />}
                  badge={pendingApprovals > 0 ? <Pill color="bg-emerald-500">{pendingApprovals}</Pill> : null} />
              )}
              {canViewRequestLogs(session.user?.email) && (
                <NavRow active={pathname.startsWith("/dashboard/request-logs")} title="Which DGX machine served each request"
                  label="Request logs" onClick={() => router.push("/dashboard/request-logs")}
                  leading={<Icon name="database" size={18} />} />
              )}
            </NavSection>
          )}
        </nav>

        {/* User card — pinned below the scrolling nav so Sign out never falls off-screen */}
        <div className="liquid-glass mx-2.5 mt-2 shrink-0 rounded-[12px] p-3">
          <div
            onClick={() => router.push("/dashboard/profile")}
            className="flex cursor-pointer items-center gap-2.5 rounded-lg px-1 py-0.5 transition-colors hover:bg-white/8"
          >
            <div className={`relative shrink-0 rounded-full ${pathname === "/dashboard/profile" ? "ring-2 ring-emerald-500" : ""}`}>
              <UserAvatar live size={34} name={session.user?.name} email={session.user?.email} />
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-[12px] font-semibold text-white" title={displayName}>{displayName}</p>
              <p className="truncate text-[11px] text-white/40" title={session.user?.email}>{session.user?.email}</p>
            </div>
            <button
              onClick={e => { e.stopPropagation(); setAvatarOpen(true); }}
              title="Change avatar" aria-label="Change avatar"
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-white/40 hover:bg-white/10 hover:text-emerald-400"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
              </svg>
            </button>
          </div>
          <button className="sign-out-btn mt-2.5" onClick={() => signOut({ callbackUrl: "/" })}>
            Sign out
          </button>
        </div>
      </div>

      <AvatarPicker open={avatarOpen} onClose={() => setAvatarOpen(false)} name={session.user?.name} email={session.user?.email} />

      {/* MAIN CONTENT */}
      <div className={`apex-main-content relative z-[3] flex h-full min-w-0 flex-col${immersive ? " apex-immersive" : ""}`}>

        {/* Header */}
        <div className={`sticky top-0 z-[9] flex items-center justify-between gap-2 px-4 transition-all duration-500 md:px-7 ${immersive ? "pointer-events-none h-0 -translate-y-full overflow-hidden opacity-0" : "h-15"}`}>

          {/* HAMBURGER — mobile only */}
          <button
            onClick={() => setMobileOpen(true)}
            aria-label="Open navigation"
            aria-expanded={mobileOpen}
            className="-ml-1 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-white/70 hover:bg-white/10 hover:text-white md:hidden"
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <line x1="3" y1="6" x2="21" y2="6" />
              <line x1="3" y1="12" x2="21" y2="12" />
              <line x1="3" y1="18" x2="21" y2="18" />
            </svg>
          </button>

          <p className="min-w-0 flex-1 truncate text-[13px] text-white/60">
            {getGreeting()}, <span className="font-semibold text-emerald-500">{displayName}</span>
          </p>

          <div className="flex shrink-0 items-center gap-2.5">
            {phase === "extracting" && !pathname?.startsWith("/dashboard/invoice-extractor") && (
              <div onClick={() => router.push("/dashboard/invoice-extractor")}
                className="liquid-glass flex cursor-pointer items-center gap-[7px] whitespace-nowrap rounded-full px-3 py-1 text-[12px] font-semibold text-emerald-500">
                <span className="inline-block h-2.5 w-2.5 shrink-0 animate-spin rounded-full border-2 border-emerald-500 border-t-transparent" />
                <span className="hidden sm:inline">Extracting… {progress}%</span>
                <span className="sm:hidden">{progress}%</span>
              </div>
            )}
            {phase === "done" && !pathname?.startsWith("/dashboard/invoice-extractor") && rows?.length > 0 && (
              <div onClick={() => router.push("/dashboard/invoice-extractor")}
                className="liquid-glass flex cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-full px-3 py-1 text-[12px] font-semibold text-emerald-500">
                ✓ {rows.length} <span className="hidden sm:inline">ready</span>
              </div>
            )}
          </div>
        </div>

        {/* Content area */}
        <div className={`dash-content relative flex min-h-0 flex-1 flex-col ${immersive ? "overflow-hidden p-0" : "overflow-y-auto px-4 pt-4 pb-2 md:px-7 md:pt-5"}`}>
          {/* each page eases in (keyed by route) */}
          <div key={pathname} className="apex-page-enter flex min-h-0 flex-1 flex-col">
            {deniedPage && (
              <div role="alert" className="mb-3 flex items-start justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-[13px] text-amber-200">
                <span>You don&apos;t have access to {PAGE_NAMES[deniedPage] || "that page"}. Ask an Apex admin to give it to you.</span>
                <button type="button" aria-label="Dismiss" onClick={() => { setDeniedPage(""); try { window.history.replaceState(null, "", pathname); } catch {} }}
                  className="shrink-0 text-amber-200/70 hover:text-amber-100">✕</button>
              </div>
            )}
            {children}
          </div>
        </div>
      </div>
    </div>
  );
}

export default function DashboardLayout({ children }) {
  return (
    <ExtractionProvider>
      <Suspense fallback={
        <div className="flex min-h-[100dvh] items-center justify-center bg-black">
          <div className="text-center text-[13px] text-white/50">Loading...</div>
        </div>
      }>
        <DashboardLayoutInner>{children}</DashboardLayoutInner>
      </Suspense>
    </ExtractionProvider>
  );
}
