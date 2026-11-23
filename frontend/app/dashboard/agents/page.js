"use client";
import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { AgentAvatar, Icon, agentAccent } from "@/lib/agentUi";

// /dashboard/agents: every agent this user may use (GET /api/agents decides), as cards.
export default function AgentsDirectory() {
  const router = useRouter();
  const [agents, setAgents] = useState(null);
  const [query, setQuery] = useState("");

  useEffect(() => {
    fetch("/api/agents", { cache: "no-store" })
      .then(r => (r.ok ? r.json() : { agents: [] }))
      .then(d => setAgents(d.agents || []))
      .catch(() => setAgents([]));
  }, []);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return agents || [];
    return (agents || []).filter(a => `${a.name} ${a.description}`.toLowerCase().includes(q));
  }, [agents, query]);

  return (
    <div className="mx-auto w-full max-w-[1100px] pb-8">
      <div className="flex flex-col gap-4 pt-1 pb-6 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.02em] text-white">Agents</h1>
          <p className="mt-1 max-w-[520px] text-[13px] leading-[1.6] text-white/55">
            Assistants built for a specific team&apos;s work. Each one keeps its own conversation and files.
          </p>
        </div>
        {agents && agents.length > 3 && (
          <label className="flex h-9 w-full items-center gap-2 rounded-[10px] border border-white/12 bg-white/5 px-3 text-white/50 focus-within:border-emerald-500/60 sm:w-[260px]">
            <Icon name="search" size={15} />
            <input
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder="Search agents"
              className="min-w-0 flex-1 bg-transparent text-[13px] text-white outline-none placeholder:text-white/35"
            />
          </label>
        )}
      </div>

      {agents === null ? (
        <p className="py-16 text-center text-[13px] text-white/50">Loading agents…</p>
      ) : agents.length === 0 ? (
        <div className="rounded-[14px] border border-white/10 bg-white/[0.04] px-6 py-14 text-center">
          <p className="text-[14px] font-medium text-white">No agents for your team yet</p>
          <p className="mt-1 text-[12.5px] text-white/50">Ask an admin to add your team to an agent.</p>
        </div>
      ) : shown.length === 0 ? (
        <p className="py-16 text-center text-[13px] text-white/50">No agent matches “{query}”.</p>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {shown.map(a => <AgentCard key={a.id} agent={a} onOpen={() => router.push(`/dashboard/agents/${a.id}`)} />)}
        </div>
      )}
    </div>
  );
}

function AgentCard({ agent, onOpen }) {
  const c = agentAccent(agent.id);
  const prompts = (agent.starter_prompts || []).slice(0, 2);
  return (
    <button
      type="button"
      onClick={onOpen}
      className="group flex flex-col rounded-[14px] border border-white/10 bg-black/30 p-4 text-left backdrop-blur-md transition-colors hover:border-white/25 hover:bg-white/[0.06]"
    >
      <div className="flex items-center gap-3">
        <AgentAvatar agent={agent} size={36} radius={10} />
        <p className="min-w-0 flex-1 truncate text-[14.5px] font-semibold text-white">{agent.name}</p>
        <span className="text-white/30 transition-colors group-hover:text-white">
          <Icon name="arrow" size={16} />
        </span>
      </div>
      <p className="mt-3 line-clamp-3 text-[12.5px] leading-[1.6] text-white/60">{agent.description || "Team agent"}</p>
      {prompts.length > 0 && (
        <div className="mt-3 flex flex-col gap-1.5">
          {prompts.map(p => (
            <span key={p} className="truncate rounded-[8px] px-2.5 py-1.5 text-[11.5px] text-white/70"
              style={{ background: `${c}14`, border: `1px solid ${c}33` }}>
              “{p}”
            </span>
          ))}
        </div>
      )}
    </button>
  );
}
