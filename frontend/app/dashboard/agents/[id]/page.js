"use client";
import { Suspense, use, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import ChatShell from "../../_chat/ChatShell";
import BosTasks from "./BosTasks";

// /dashboard/agents/<id>: every team agent has its OWN chat page here (opened from Agents in
// the side menu or the Agents page): its own conversation ("agent:<id>"), file upload and tools.
// Who may use an agent is decided by the backend (GET /api/agents and again on every message).
export default function AgentPage({ params }) {
  const { id } = use(params);
  return <Suspense fallback={<Centered text="Opening agent…" />}><AgentPageInner id={id} /></Suspense>;
}

function AgentPageInner({ id }) {
  const router = useRouter();
  const tabParam = useSearchParams().get("tab");
  const [state, setState] = useState({ loading: true, agent: null });

  useEffect(() => {
    let cancelled = false;
    fetch("/api/agents", { cache: "no-store" })
      .then(r => (r.ok ? r.json() : { agents: [] }))
      .then(d => {
        if (cancelled) return;
        setState({ loading: false, agent: (d.agents || []).find(a => a.id === id) || null });
      })
      .catch(() => !cancelled && setState({ loading: false, agent: null }));
    return () => { cancelled = true; };
  }, [id]);

  if (state.loading) return <Centered text="Opening agent…" />;
  if (!state.agent) {
    return (
      <Centered text="You don't have access to this agent. Ask an admin to add you to its team.">
        <Link href="/dashboard/agents" style={{ color: "var(--pa)", fontSize: 13, fontWeight: 600 }}>See your agents →</Link>
      </Centered>
    );
  }
  if ((state.agent.guided_tasks || []).length > 0) {
    // BOS Agent (2026-12-09): Chat is the main view; Tasks is a panel on the RIGHT (slide-over on small screens)
    return <ChatWithTasks agent={state.agent} />;
  }
  return <ChatShell useCaseId={`agent:${state.agent.id}`} agent={state.agent} />;
}

function ChatWithTasks({ agent }) {
  const [open, setOpen] = useState(true);
  useEffect(() => {                                   // remember the user's choice; closed by default on small screens
    const v = localStorage.getItem("bosTasksOpen");
    setOpen(v === null ? window.innerWidth >= 1000 : v === "1");
  }, []);
  const toggle = v => { setOpen(v); localStorage.setItem("bosTasksOpen", v ? "1" : "0"); };
  return (
    <div className={`cwt ${open ? "has-panel" : ""}`}>
      <style>{`
        .cwt{display:flex;flex:1;min-height:0;gap:14px;position:relative}
        .cwt-chat{flex:1;min-width:0;display:flex;flex-direction:column;min-height:0}
        /* dark glass panel (2026-12-09): the theme's --app-bg is transparent, so the light page showed through */
        .cwt-panel{width:360px;flex-shrink:0;min-height:0;overflow-y:auto;border-radius:16px;
          border:1px solid rgba(var(--pa-rgb),.22);
          background:linear-gradient(180deg, rgba(6,24,18,.97), rgba(3,10,8,.98));
          backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
          box-shadow:0 12px 40px rgba(0,0,0,.45), inset 0 1px 0 rgba(255,255,255,.04);
          --app-bg:#05110d; --app-card:rgba(255,255,255,.045); --app-border:rgba(255,255,255,.09);
          --app-text:rgba(236,253,245,.92); --app-text-muted:rgba(236,253,245,.5);
          --app-purple:var(--pa-l); --app-purple-light:rgba(var(--pa-rgb),.1); --app-purple-border:rgba(var(--pa-rgb),.3);
          --app-input-bg:rgba(0,0,0,.35); --app-hover:rgba(255,255,255,.07); color-scheme:dark}
        .cwt-panel::-webkit-scrollbar{width:4px}.cwt-panel::-webkit-scrollbar-thumb{background:rgba(var(--pa-rgb),.25);border-radius:99px}
        .cwt-tab{position:absolute;right:0;top:0;z-index:5;display:flex;align-items:center;gap:6px;padding:6px 12px;border-radius:99px;
          font-size:12.5px;font-weight:600;cursor:pointer;border:1px solid rgba(var(--pa-rgb),.5);background:rgba(4,16,12,.9);color:var(--pa-l);box-shadow:0 4px 16px rgba(0,0,0,.4)}
        .cwt-close{position:sticky;top:8px;float:right;margin:8px 8px 0 0;z-index:2;width:26px;height:26px;border-radius:50%;cursor:pointer;
          border:1px solid rgba(255,255,255,.12);background:rgba(0,0,0,.45);color:rgba(236,253,245,.7);font-size:14px;line-height:1}
        /* ChatShell's .chat-outer bleeds past the page padding with negative margins; next to the panel
           it must stop at its own right edge (desktop only; on small screens the panel floats over it) */
        @media (min-width: 1000px){ .cwt.has-panel .chat-outer{ margin-right:0 !important; width:calc(100% + 28px) !important } }
        @media (max-width: 999px){
          .cwt-panel{position:fixed;right:0;top:0;bottom:0;width:min(380px,92vw);border-radius:16px 0 0 16px;z-index:60}
          .cwt-shade{position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:59}
        }
      `}</style>
      <div className="cwt-chat"><ChatShell useCaseId={`agent:${agent.id}`} agent={agent} /></div>
      {open ? (
        <>
          <div className="cwt-shade" onClick={() => toggle(false)} style={{ display: "none" }} />
          <style>{`@media (max-width: 999px){.cwt-shade{display:block !important}}`}</style>
          <aside className="cwt-panel" aria-label="Agent tasks">
            <button className="cwt-close" onClick={() => toggle(false)} title="Hide tasks">×</button>
            <BosTasks agent={agent} />
          </aside>
        </>
      ) : (
        <button className="cwt-tab" onClick={() => toggle(true)} title="Show tasks">✦ Tasks</button>
      )}
    </div>
  );
}

function Centered({ text, children }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12, alignItems: "center", justifyContent: "center", height: "60vh", textAlign: "center" }}>
      <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>{text}</p>
      {children}
    </div>
  );
}
