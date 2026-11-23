"use client";
import { use, useEffect, useState } from "react";
import Link from "next/link";
import ChatShell from "../../_chat/ChatShell";

// /dashboard/agents/<id>: every team agent has its OWN chat page here (opened from Agents in
// the side menu or the Agents page): its own conversation ("agent:<id>"), file upload and tools.
// Who may use an agent is decided by the backend (GET /api/agents and again on every message).
export default function AgentPage({ params }) {
  const { id } = use(params);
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
  return <ChatShell useCaseId={`agent:${state.agent.id}`} agent={state.agent} />;
}

function Centered({ text, children }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12, alignItems: "center", justifyContent: "center", height: "60vh", textAlign: "center" }}>
      <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>{text}</p>
      {children}
    </div>
  );
}
