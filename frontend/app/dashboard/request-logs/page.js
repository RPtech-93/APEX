"use client";
import { Icon } from "@/lib/agentUi";
import { useState, useEffect, useCallback } from "react";
import { useSession } from "next-auth/react";
import { canViewRequestLogs } from "@/lib/requestLogViewers";

// Every model call the backend makes (chat, file summaries, agents, OCR, Credit vision):
// who asked, from which feature, and which DGX Spark answered it.

const PERIODS = [["1", "Last hour"], ["6", "Last 6 hours"], ["24", "Last 24 hours"], ["168", "Last 7 days"], ["720", "Last 30 days"]];
const MACHINE_COLORS = [["097c", "#2563eb"], ["60ea", "#9333ea"]];

const card = { background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14 };
const pill = (bg, fg) => ({ fontSize: 11, fontWeight: 700, background: bg, color: fg, padding: "3px 10px", borderRadius: 99, display: "inline-block", whiteSpace: "nowrap" });
const select = { fontSize: 12, fontWeight: 600, padding: "6px 10px", borderRadius: 8, background: "var(--app-bg)", color: "var(--app-text)", border: "1px solid var(--app-border)", maxWidth: "100%" };
const th = { textAlign: "left", padding: "10px 12px", color: "var(--app-text-muted)", fontWeight: 600, fontSize: 11, textTransform: "uppercase", letterSpacing: 0.3, whiteSpace: "nowrap" };
const td = { padding: "8px 12px", color: "var(--app-text)", verticalAlign: "top" };

const machineColor = (m) => (MACHINE_COLORS.find(([k]) => (m || "").includes(k)) || [null, "#64748b"])[1];

function MachineBadge({ machine }) {
  const c = machineColor(machine);
  return <span style={pill(`${c}1f`, c)}>{machine || "—"}</span>;
}

function StatusBadge({ status }) {
  const map = { ok: pill("#f0fdf4", "#15803d"), error: pill("#fef2f2", "#b91c1c"), stopped: pill("#fff7ed", "#c2410c") };
  return <span style={map[status] || pill("#f1f5f9", "#475569")}>{status}</span>;
}

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function fmtMs(ms) {
  if (ms == null) return "—";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function MachineCard({ name, services, stats }) {
  const c = machineColor(name);
  return (
    <div style={{ ...card, padding: 16, flex: "1 1 280px", minWidth: 0, borderTop: `3px solid ${c}` }}>
      <p style={{ fontSize: 15, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>{name}</p>
      <div style={{ display: "flex", gap: 18, margin: "10px 0 12px", flexWrap: "wrap" }}>
        {[["Requests", stats?.requests ?? 0], ["Errors", stats?.errors ?? 0], ["Avg time", fmtMs(stats?.avg_ms)]].map(([k, v]) => (
          <div key={k}>
            <p style={{ fontSize: 20, fontWeight: 700, color: "var(--app-text)", margin: 0, fontVariantNumeric: "tabular-nums" }}>{v}</p>
            <p style={{ fontSize: 11, color: "var(--app-text-muted)", margin: 0 }}>{k}</p>
          </div>
        ))}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        {services.map(s => (
          <div key={s.service} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, color: "var(--app-text)" }}>
            <span style={{ width: 8, height: 8, borderRadius: 99, background: s.up ? "#16a34a" : "#dc2626", flexShrink: 0 }} />
            <span style={{ flex: 1 }}>{s.service}</span>
            <span style={{ color: s.up ? "var(--app-text-muted)" : "#dc2626" }}>{s.up ? `up · ${s.ms} ms` : "DOWN"}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function RequestLogsPage() {
  const { data: session, status } = useSession();
  const [hours, setHours] = useState("24");
  const [email, setEmail] = useState("");
  const [machine, setMachine] = useState("");
  const [result, setResult] = useState("");
  const [auto, setAuto] = useState(true);
  const [data, setData] = useState(null);
  const [health, setHealth] = useState([]);
  const [error, setError] = useState("");

  const allowed = canViewRequestLogs(session?.user?.email);

  const load = useCallback(async () => {
    const q = new URLSearchParams({ hours, limit: "300" });
    if (email) q.set("email", email);
    if (machine) q.set("machine", machine);
    if (result) q.set("status", result);
    const [logs, h] = await Promise.all([
      fetch(`/api/admin/request-logs?${q}`, { cache: "no-store" }).then(r => r.json().then(d => ({ ok: r.ok, d }))).catch(() => ({ ok: false, d: {} })),
      fetch("/api/admin/request-logs/health", { cache: "no-store" }).then(r => r.json()).catch(() => ({})),
    ]);
    if (!logs.ok) { setError(logs.d.error || "Could not load the logs."); return; }
    setError("");
    setData(logs.d);
    setHealth(h.services || []);
  }, [hours, email, machine, result]);

  useEffect(() => {
    if (!allowed) return;
    load();
    if (!auto) return;
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [allowed, auto, load]);

  if (status === "loading" || !session) return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "60vh" }}>
      <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>Loading...</p>
    </div>
  );

  if (!allowed) return (
    <div style={{ maxWidth: 480, margin: "80px auto", textAlign: "center", ...card, padding: 32 }}>
      <div style={{ display: "flex", justifyContent: "center", color: "var(--pa)" }}><Icon name="lock" size={30} /></div>
      <p style={{ fontSize: 15, fontWeight: 600, color: "var(--app-text)", margin: "10px 0 4px" }}>Not available</p>
      <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: 0 }}>This page is restricted.</p>
    </div>
  );

  const machineNames = [...new Set([...health.map(s => s.machine), ...(data?.by_machine || []).map(m => m.machine)])];
  const statsFor = (m) => (data?.by_machine || []).find(x => x.machine === m);

  return (
    <div style={{ maxWidth: 1200, margin: "0 auto", padding: "8px 16px", width: "100%", boxSizing: "border-box" }}>
      <div style={{ marginBottom: 16, display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
        <div>
          <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>Request logs</h1>
          <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "4px 0 0" }}>
            Every model request: who sent it, from which feature, and which DGX machine answered it.
          </p>
        </div>
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <label style={{ fontSize: 12, color: "var(--app-text-muted)", display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
            <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} /> Auto-refresh (10 s)
          </label>
          <button onClick={load} style={{ fontSize: 12, fontWeight: 600, padding: "6px 14px", borderRadius: 8, cursor: "pointer", background: "var(--app-purple-light)", color: "var(--app-purple)", border: "1px solid var(--app-purple-border)" }}>↻ Refresh</button>
        </div>
      </div>

      {error && <div style={{ ...card, padding: "10px 16px", marginBottom: 16, fontSize: 13, color: "#b91c1c" }}>{error}</div>}

      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginBottom: 16 }}>
        {machineNames.map(m => (
          <MachineCard key={m} name={m} services={health.filter(s => s.machine === m)} stats={statsFor(m)} />
        ))}
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12, alignItems: "center" }}>
        <select style={select} value={hours} onChange={e => setHours(e.target.value)}>
          {PERIODS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <select style={select} value={email} onChange={e => setEmail(e.target.value)}>
          <option value="">All users</option>
          {(data?.users || []).map(u => <option key={u} value={u}>{u}</option>)}
        </select>
        <select style={select} value={machine} onChange={e => setMachine(e.target.value)}>
          <option value="">All machines</option>
          {(data?.machines || []).map(m => <option key={m} value={m}>{m}</option>)}
        </select>
        <select style={select} value={result} onChange={e => setResult(e.target.value)}>
          <option value="">Any status</option>
          {["ok", "error", "stopped"].map(s => <option key={s} value={s}>{s}</option>)}
        </select>
        <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>
          {data ? `${data.total} request${data.total === 1 ? "" : "s"}${data.total > data.rows.length ? ` · showing newest ${data.rows.length}` : ""}` : "Loading…"}
        </span>
      </div>

      <div style={{ ...card, overflow: "hidden" }}>
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
            <thead>
              <tr style={{ borderBottom: "1px solid var(--app-border)" }}>
                {["Time", "User", "Feature", "Type", "Model", "DGX machine", "Status", "Took", "Tokens in / out"].map(h => <th key={h} style={th}>{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {(data?.rows || []).map(r => (
                <tr key={r.id} style={{ borderBottom: "1px solid var(--app-border)" }} title={r.error || ""}>
                  <td style={{ ...td, whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>{fmtTime(r.ts)}</td>
                  <td style={{ ...td, overflowWrap: "anywhere" }}>{r.email}</td>
                  <td style={{ ...td, fontFamily: "ui-monospace, monospace", fontSize: 11, whiteSpace: "nowrap" }}>{r.path || "—"}</td>
                  <td style={td}>{r.kind}</td>
                  <td style={{ ...td, whiteSpace: "nowrap" }}>{r.model}</td>
                  <td style={td}><MachineBadge machine={r.machine} /></td>
                  <td style={td}>
                    <StatusBadge status={r.status} />
                    {r.error && <p style={{ fontSize: 11, color: "#b91c1c", margin: "4px 0 0", maxWidth: 260, overflowWrap: "anywhere" }}>{r.error}</p>}
                  </td>
                  <td style={{ ...td, whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>{fmtMs(r.duration_ms)}</td>
                  <td style={{ ...td, whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>
                    {r.prompt_tokens == null && r.completion_tokens == null ? "—" : `${r.prompt_tokens ?? "?"} / ${r.completion_tokens ?? "?"}`}
                  </td>
                </tr>
              ))}
              {data && data.rows.length === 0 && (
                <tr><td colSpan={9} style={{ ...td, textAlign: "center", padding: 28, color: "var(--app-text-muted)" }}>No requests in this period.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
