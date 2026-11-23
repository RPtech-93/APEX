"use client";
import { useSession } from "next-auth/react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

// Actions proposed by agents (emails, tickets). Nothing is sent until a person
// clicks Approve here; the backend checks who may decide (requester or admin).

const STATUS_STYLE = {
  pending:  { bg: "#fef3c7", fg: "#92400e", label: "Waiting" },
  sent:     { bg: "#dcfce7", fg: "#166534", label: "Sent" },
  approved: { bg: "#dcfce7", fg: "#166534", label: "Approved" },
  rejected: { bg: "#f1f5f9", fg: "#475569", label: "Rejected" },
  failed:   { bg: "#fee2e2", fg: "#991b1b", label: "Failed" },
};

function when(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function Item({ it, onDecide, busy }) {
  const [open, setOpen] = useState(it.status === "pending");
  const s = STATUS_STYLE[it.status] || STATUS_STYLE.pending;
  const p = it.payload || {};
  return (
    <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, padding: 16, marginBottom: 12 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", cursor: "pointer" }} onClick={() => setOpen(o => !o)}>
        <span style={{ fontSize: 11, fontWeight: 600, background: s.bg, color: s.fg, padding: "3px 10px", borderRadius: 99 }}>{s.label}</span>
        <p style={{ flex: "1 1 200px", minWidth: 0, margin: 0, fontSize: 14, fontWeight: 600, color: "var(--app-text)", overflowWrap: "anywhere" }}>{it.title}</p>
        <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>{it.agent_id} · {when(it.created_at)}</span>
      </div>
      {open && (
        <div style={{ marginTop: 12 }}>
          <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: "0 0 8px" }}>
            Proposed for {it.requested_by}
            {it.decided_by && <> · {it.status === "rejected" ? "rejected" : "approved"} by {it.decided_by} {when(it.decided_at)}</>}
          </p>
          {it.kind === "email" ? (
            <div style={{ fontSize: 13, color: "var(--app-text)", border: "1px solid var(--app-border)", borderRadius: 8, padding: 12 }}>
              <p style={{ margin: "0 0 4px", overflowWrap: "anywhere" }}><b>To:</b> {(p.to || []).join(", ")}</p>
              <p style={{ margin: "0 0 10px" }}><b>Subject:</b> {p.subject}</p>
              <pre style={{ margin: 0, whiteSpace: "pre-wrap", fontFamily: "inherit", overflowWrap: "anywhere" }}>{p.body}</pre>
            </div>
          ) : (
            <pre style={{ fontSize: 12, color: "var(--app-text)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(p, null, 2)}</pre>
          )}
          {it.result && <p style={{ fontSize: 12, color: it.status === "failed" ? "#ef4444" : "var(--app-text-muted)", margin: "8px 0 0" }}>{it.result}</p>}
          {it.can_decide && (
            <div style={{ display: "flex", gap: 8, marginTop: 12 }}>
              <button disabled={busy} onClick={() => onDecide(it, "approve")}
                style={{ padding: "8px 18px", borderRadius: 8, border: "none", background: "var(--pa)", color: "#fff", fontWeight: 600, cursor: busy ? "wait" : "pointer" }}>
                Approve &amp; send
              </button>
              <button disabled={busy} onClick={() => onDecide(it, "reject")}
                style={{ padding: "8px 18px", borderRadius: 8, border: "1px solid var(--app-border)", background: "transparent", color: "var(--app-text)", cursor: busy ? "wait" : "pointer" }}>
                Reject
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// Results of scheduled / event agent jobs. Admins also get "Run now" per schedule.
function Reports({ isAdmin }) {
  const [reports, setReports] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [open, setOpen] = useState(null);
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    fetch("/api/agents/reports", { cache: "no-store" }).then(r => r.json())
      .then(d => setReports(d.reports || [])).catch(() => setReports([]));
  }, []);
  useEffect(() => {
    load();
    fetch("/api/agents", { cache: "no-store" }).then(r => r.json())
      .then(d => setJobs((d.agents || []).flatMap(a => (a.schedules || []).map(j => ({ agent: a, job: j })))))
      .catch(() => {});
  }, [load]);

  async function runNow(agentId, jobId) {
    setNote("Queued — the report appears here in a minute or two.");
    try {
      const r = await fetch(`/api/agents/${agentId}/jobs/${jobId}/run`, { method: "POST" });
      const d = await r.json();
      if (!r.ok) setNote(d.error || "Could not queue the job.");
      else if (!d.worker_alive) setNote("Queued, but the background worker is not running — tell the Apex team.");
    } catch { setNote("Could not reach the server."); }
    setTimeout(load, 20000); setTimeout(load, 60000);
  }

  return (
    <div>
      {isAdmin && jobs.length > 0 && (
        <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, padding: 14, marginBottom: 16 }}>
          <p style={{ fontSize: 13, fontWeight: 600, color: "var(--app-text)", margin: "0 0 8px" }}>Scheduled jobs</p>
          {jobs.map(({ agent, job }) => (
            <div key={agent.id + job.id} style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", padding: "4px 0" }}>
              <span style={{ flex: "1 1 220px", fontSize: 13, color: "var(--app-text)" }}>
                {agent.name} · {job.id} <span style={{ color: "var(--app-text-muted)" }}>({job.at} IST, {(job.days || []).join(" ")})</span>
              </span>
              <button onClick={() => runNow(agent.id, job.id)}
                style={{ padding: "5px 12px", borderRadius: 8, border: "1px solid var(--app-border)", background: "transparent", color: "var(--app-text)", fontSize: 12, cursor: "pointer" }}>
                Run now
              </button>
            </div>
          ))}
          {note && <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: "8px 0 0" }}>{note}</p>}
        </div>
      )}
      {reports === null ? <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>Loading…</p>
        : reports.length === 0 ? <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>No agent reports yet.</p>
        : reports.map(r => (
          <div key={r.id} style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, padding: 16, marginBottom: 12 }}>
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", cursor: "pointer" }} onClick={() => setOpen(open === r.id ? null : r.id)}>
              <p style={{ flex: "1 1 200px", minWidth: 0, margin: 0, fontSize: 14, fontWeight: 600, color: "var(--app-text)", overflowWrap: "anywhere" }}>{r.title}</p>
              <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>{when(r.created_at)}</span>
            </div>
            {open === r.id && (
              <div className="markdown-body" style={{ marginTop: 12, fontSize: 13, color: "var(--app-text)", overflowX: "auto" }}>
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{r.body}</ReactMarkdown>
              </div>
            )}
          </div>
        ))}
    </div>
  );
}

export default function ApprovalsPage() {
  const { data: session, status } = useSession();
  const isAdmin = ["admin", "developer", "tester"].includes(session?.user?.role);
  const router = useRouter();
  const [tab, setTab] = useState("pending");
  const [items, setItems] = useState(null);
  const [scope, setScope] = useState("mine");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  useEffect(() => { if (status === "unauthenticated") router.push("/"); }, [status]);

  const load = useCallback(() => {
    if (tab === "reports") return;
    fetch(`/api/agents/approvals${tab === "pending" ? "?status=pending" : ""}`, { cache: "no-store" })
      .then(r => r.json()).then(d => { setItems(d.approvals || []); setScope(d.scope || "mine"); })
      .catch(() => setItems([]));
  }, [tab]);
  useEffect(() => { setItems(null); load(); }, [load]);

  async function decide(it, decision) {
    if (decision === "approve" && !window.confirm(`Send "${it.title}" now?`)) return;
    setBusy(true); setMsg("");
    try {
      const r = await fetch(`/api/agents/approvals/${it.id}/${decision}`, { method: "POST" });
      const d = await r.json();
      setMsg(r.ok ? (d.status === "failed" ? `Failed: ${d.result}` : d.status === "sent" ? `Sent: ${d.result}` : "Rejected.") : d.error || "Error");
    } catch { setMsg("Could not reach the server."); }
    setBusy(false); load();
  }

  return (
    <div style={{ maxWidth: 1100, margin: "0 auto", padding: "8px 16px", width: "100%", boxSizing: "border-box" }}>
      <div style={{ marginBottom: 20 }}>
        <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>Approvals</h1>
        <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "4px 0 0" }}>
          Emails and tickets agents have prepared, and reports from scheduled agent jobs. Nothing is sent until someone approves it.
          {scope === "all" ? " You are an admin: you see everyone's items." : " You see items proposed for you."}
        </p>
      </div>
      <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
        {[["pending", "Waiting"], ["all", "History"], ["reports", "Reports"]].map(([k, l]) => (
          <button key={k} onClick={() => setTab(k)}
            style={{ padding: "6px 14px", borderRadius: 99, fontSize: 13, cursor: "pointer",
                     border: "1px solid var(--app-border)", fontWeight: tab === k ? 600 : 400,
                     background: tab === k ? "var(--app-purple-light)" : "transparent",
                     color: tab === k ? "var(--app-purple)" : "var(--app-text)" }}>{l}</button>
        ))}
      </div>
      {msg && <p style={{ fontSize: 13, color: "var(--app-text)", margin: "0 0 12px" }}>{msg}</p>}
      {tab === "reports" ? <Reports isAdmin={isAdmin} />
        : items === null ? <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>Loading…</p>
        : items.length === 0 ? <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>{tab === "pending" ? "Nothing waiting for approval." : "No items yet."}</p>
        : items.map(it => <Item key={it.id} it={it} onDecide={decide} busy={busy} />)}
    </div>
  );
}
