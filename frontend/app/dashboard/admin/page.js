"use client";
import { Icon } from "@/lib/agentUi";
import { useState, useEffect, useCallback } from "react";
import { useSession } from "next-auth/react";
import { useRouter } from "next/navigation";
import { createPortal } from "react-dom";
import AccessDropdown from "./AccessDropdown";
import AgentAccessSelect from "./AgentAccessSelect";

const ADMIN_ROLES = ["admin", "developer", "tester"];
const VALID_ROLES = ["admin", "manager", "MD", "developer", "tester", "employee"];
const ROOT_ADMIN_EMAIL = "admin@rptechindia.com";
const NEW_TEAM = "__new__";

function fmtDate(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString("en-IN", {
    day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

const card = { background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14 };
const pill = (bg, fg) => ({ fontSize: 11, fontWeight: 700, background: bg, color: fg, padding: "3px 10px", borderRadius: 99, display: "inline-block" });

function RoleBadge({ role }) {
  const map = {
    admin: pill("#fef9c3", "#a16207"), manager: pill("#fef9c3", "#a16207"), MD: pill("#fef9c3", "#a16207"),
    developer: pill("#e0e7ff", "#4338ca"), tester: pill("#e0e7ff", "#4338ca"),
    employee: pill("#f0fdf4", "#15803d"),
  };
  return <span style={map[role] || pill("#f1f5f9", "#475569")}>{role}</span>;
}

function StatusBadge({ status }) {
  const map = {
    active: pill("#f0fdf4", "#15803d"), pending: pill("#fff7ed", "#c2410c"),
    rejected: pill("#fef2f2", "#b91c1c"), inactive: pill("#f1f5f9", "#475569"),
  };
  return <span style={map[status] || pill("#f1f5f9", "#475569")}>{status}</span>;
}

function btnStyle(kind) {
  const base = { fontSize: 12, fontWeight: 600, padding: "6px 14px", borderRadius: 8, cursor: "pointer", border: "1px solid transparent" };
  if (kind === "approve") return { ...base, background: "var(--pa)", color: "#fff" };
  if (kind === "reject") return { ...base, background: "rgba(239,68,68,0.12)", color: "#dc2626", border: "1px solid rgba(239,68,68,0.3)" };
  if (kind === "danger") return { ...base, background: "rgba(239,68,68,0.1)", color: "#dc2626", border: "1px solid rgba(239,68,68,0.25)" };
  return { ...base, background: "var(--app-purple-light)", color: "var(--app-purple)", border: "1px solid var(--app-purple-border)" };
}

export default function AdminPage() {
  const { data: session, status } = useSession();
  const router = useRouter();
  const [tab, setTab] = useState("pending");
  const [pending, setPending] = useState([]);
  const [allUsers, setAllUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState(null);
  const [toast, setToast] = useState("");
  const [rejectTarget, setRejectTarget] = useState(null);
  const [rejectReason, setRejectReason] = useState("");
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleteConfirmText, setDeleteConfirmText] = useState("");
  const [teams, setTeams] = useState([]);
  const [accessMap, setAccessMap] = useState({});        // user id -> {all, items, team_agents}
  const [accessOptions, setAccessOptions] = useState(null);

  const role = session?.user?.role || "employee";
  const isAdmin = ADMIN_ROLES.includes(role);

  const loadPending = useCallback(async () => {
    const res = await fetch("/api/admin/users/pending", { cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    setPending(data.users || []);
  }, []);

  const loadAllUsers = useCallback(async () => {
    const res = await fetch("/api/admin/users", { cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    setAllUsers(data.users || []);
  }, []);

  const loadTeams = useCallback(async () => {
    const res = await fetch("/api/admin/teams", { cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    setTeams(data.teams || []);
  }, []);

  // Page / agent access per user (Access column) — backend services/page_access.py
  const loadAccess = useCallback(async () => {
    const [m, o] = await Promise.all([
      fetch("/api/admin/access/users", { cache: "no-store" }).then(r => r.json()).catch(() => ({})),
      fetch("/api/admin/access/options", { cache: "no-store" }).then(r => r.json()).catch(() => null),
    ]);
    setAccessMap(m.access || {});
    if (o) setAccessOptions(o);
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    await Promise.all([loadPending(), loadAllUsers(), loadTeams(), loadAccess()]);
    setLoading(false);
  }, [loadPending, loadAllUsers, loadTeams, loadAccess]);

  useEffect(() => { if (status === "unauthenticated") router.push("/"); }, [status]);
  useEffect(() => { if (isAdmin) loadAll(); }, [isAdmin, loadAll]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 3500);
    return () => clearTimeout(t);
  }, [toast]);

  async function approve(u) {
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}/approve`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ permissions: [] }),
      });
      const data = await res.json();
      setToast(data.success ? `Approved ${u.email}` : (data.error || "Approve failed"));
      if (data.success) await loadAll();
    } catch { setToast("Server error while approving."); }
    setBusyId(null);
  }

  async function confirmReject() {
    const u = rejectTarget;
    if (!u) return;
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}/reject`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason: rejectReason }),
      });
      const data = await res.json();
      setToast(data.success ? `Rejected ${u.email}` : (data.error || "Reject failed"));
      if (data.success) await loadAll();
    } catch { setToast("Server error while rejecting."); }
    setBusyId(null);
    setRejectTarget(null); setRejectReason("");
  }

  async function changeRole(u, newRole) {
    if (u.email === ROOT_ADMIN_EMAIL) return;
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}/role`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ role: newRole }),
      });
      const data = await res.json();
      setToast(data.success ? `${u.email} role → ${newRole}` : (data.error || "Role change failed"));
      if (data.success) await Promise.all([loadAllUsers(), loadAccess()]);
    } catch { setToast("Server error while changing role."); }
    setBusyId(null);
  }

  // Team decides which team-based agents (e.g. Credit Agent) the user sees.
  async function changeTeam(u, value) {
    let team = value;
    if (value === NEW_TEAM) {
      team = (window.prompt(`New team for ${u.email}:`) || "").trim();
      if (!team) return;
    }
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}/team`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ team }),
      });
      const data = await res.json();
      setToast(data.success ? `${u.email} team → ${data.team || "none"}` : (data.error || "Team change failed"));
      if (data.success) await Promise.all([loadAllUsers(), loadTeams(), loadAccess()]);
    } catch { setToast("Server error while changing team."); }
    setBusyId(null);
  }

  async function deactivate(u) {
    if (u.email === ROOT_ADMIN_EMAIL) return;
    if (!confirm(`Deactivate ${u.email}? They won't be able to sign in.`)) return;
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}/deactivate`, { method: "POST" });
      const data = await res.json();
      setToast(data.success ? `Deactivated ${u.email}` : "Deactivate failed");
      if (data.success) await loadAllUsers();
    } catch { setToast("Server error while deactivating."); }
    setBusyId(null);
  }

  async function activate(u) {
    if (!confirm(`Activate ${u.email}? They will be able to sign in again.`)) return;
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}/activate`, { method: "POST" });
      const data = await res.json();
      setToast(data.success ? `Activated ${u.email}` : (data.error || "Activate failed"));
      if (data.success) await loadAllUsers();
    } catch { setToast("Server error while activating."); }
    setBusyId(null);
  }

  // typed confirmation ignores case and surrounding spaces
  const deleteConfirmed = !!deleteTarget && deleteConfirmText.trim().toLowerCase() === deleteTarget.email.toLowerCase();

  async function confirmDelete() {
    const u = deleteTarget;
    if (!u || !deleteConfirmed) return;
    setBusyId(u.id);
    try {
      const res = await fetch(`/api/admin/users/${u.id}`, { method: "DELETE" });
      const data = await res.json();
      setToast(data.success ? `Deleted ${u.email}` : (data.error || "Delete failed"));
      if (data.success) await loadAll();
    } catch { setToast("Server error while deleting."); }
    setBusyId(null);
    setDeleteTarget(null); setDeleteConfirmText("");
  }

  if (status === "loading" || !session) return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "60vh" }}>
      <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>Loading...</p>
    </div>
  );

  if (!isAdmin) return (
    <div style={{ maxWidth: 480, margin: "80px auto", textAlign: "center", ...card, padding: 32 }}>
      <div style={{ display: "flex", justifyContent: "center", color: "var(--pa)" }}><Icon name="lock" size={30} /></div>
      <p style={{ fontSize: 15, fontWeight: 600, color: "var(--app-text)", margin: "10px 0 4px" }}>Admin access required</p>
      <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: 0 }}>
        This page is restricted to APEX admins. Contact an admin if you need access approved.
      </p>
    </div>
  );

  return (
    <div style={{ maxWidth: 1100, margin: "0 auto", padding: "8px 16px", width: "100%", boxSizing: "border-box" }}>
      {/* Header */}
      <div style={{ marginBottom: 20, display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
        <div>
          <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>Access Requests</h1>
          <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "4px 0 0" }}>
            Approve or reject new APEX registrations, and manage existing user roles.
          </p>
        </div>
        <button onClick={loadAll} style={btnStyle("neutral")}>↻ Refresh</button>
      </div>

      {toast && (
        <div style={{ ...card, padding: "10px 16px", marginBottom: 16, fontSize: 13, color: "var(--app-text)", background: "var(--app-purple-light)" }}>
          {toast}
        </div>
      )}

      {/* Tabs */}
      <div style={{ display: "flex", gap: 6, marginBottom: 16, borderBottom: "1px solid var(--app-border)" }}>
        {[["pending", `Pending Requests${pending.length ? ` (${pending.length})` : ""}`], ["all", "All Users"]].map(([key, label]) => (
          <button key={key} onClick={() => setTab(key)}
            style={{
              padding: "8px 16px", fontSize: 13, fontWeight: 600, cursor: "pointer",
              background: "transparent", border: "none",
              borderBottom: tab === key ? "2px solid var(--app-purple)" : "2px solid transparent",
              color: tab === key ? "var(--app-purple)" : "var(--app-text-muted)",
            }}>
            {label}
          </button>
        ))}
      </div>

      {loading ? (
        <p style={{ fontSize: 13, color: "var(--app-text-muted)" }}>Loading…</p>
      ) : tab === "pending" ? (
        pending.length === 0 ? (
          <div style={{ ...card, padding: 32, textAlign: "center" }}>
            <div style={{ display: "flex", justifyContent: "center", color: "var(--pa)" }}><Icon name="check" size={28} /></div>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "8px 0 0" }}>No pending requests. All caught up.</p>
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {pending.map(u => (
              <div key={u.id} style={{ ...card, padding: 16, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                <div style={{ minWidth: 0, flex: "1 1 240px" }}>
                  <p style={{ fontSize: 14, fontWeight: 600, color: "var(--app-text)", margin: 0, overflowWrap: "anywhere" }}>{u.full_name || "—"}</p>
                  <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: "2px 0 0", overflowWrap: "anywhere" }}>{u.email}</p>
                  <p style={{ fontSize: 11, color: "var(--app-text-muted)", margin: "4px 0 0" }}>
                    {u.department ? `${u.department} · ` : ""}Requested {fmtDate(u.created_at)}
                  </p>
                </div>
                <div style={{ display: "flex", gap: 8, flexShrink: 0 }}>
                  <button disabled={busyId === u.id} style={btnStyle("approve")} onClick={() => approve(u)}>
                    {busyId === u.id ? "…" : "✓ Approve"}
                  </button>
                  <button disabled={busyId === u.id} style={btnStyle("reject")} onClick={() => { setRejectTarget(u); setRejectReason(""); }}>
                    ✕ Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        )
      ) : (
        <div style={{ ...card, overflow: "hidden" }}>
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
              <thead>
                <tr style={{ borderBottom: "1px solid var(--app-border)" }}>
                  {["Name", "Email", "Role", "Team", "Access", "Agent access", "Status", "Actions"].map(h => (
                    <th key={h} style={{ textAlign: "left", padding: "10px 14px", color: "var(--app-text-muted)", fontWeight: 600, fontSize: 11, textTransform: "uppercase", letterSpacing: 0.3 }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {allUsers.map(u => (
                  <tr key={u.id} style={{ borderBottom: "1px solid var(--app-border)" }}>
                    <td style={{ padding: "10px 14px", color: "var(--app-text)" }}>{u.full_name || "—"}</td>
                    <td style={{ padding: "10px 14px", color: "var(--app-text)", overflowWrap: "anywhere" }}>{u.email}</td>
                    <td style={{ padding: "10px 14px" }}>
                      {u.email === ROOT_ADMIN_EMAIL ? <RoleBadge role={u.role} /> : (
                        <select
                          value={u.role}
                          disabled={busyId === u.id}
                          onChange={e => changeRole(u, e.target.value)}
                          style={{ fontSize: 12, fontWeight: 600, padding: "4px 8px", borderRadius: 6, background: "var(--app-bg)", color: "var(--app-text)", border: "1px solid var(--app-border)" }}
                        >
                          {VALID_ROLES.map(r => <option key={r} value={r}>{r}</option>)}
                        </select>
                      )}
                    </td>
                    <td style={{ padding: "10px 14px" }}>
                      <select
                        value={u.team || ""}
                        disabled={busyId === u.id}
                        onChange={e => changeTeam(u, e.target.value)}
                        style={{ fontSize: 12, fontWeight: 600, padding: "4px 8px", borderRadius: 6, background: "var(--app-bg)", color: "var(--app-text)", border: "1px solid var(--app-border)" }}
                      >
                        <option value="">— none —</option>
                        {[...new Set([...teams, ...(u.team ? [u.team] : [])])].map(t => <option key={t} value={t}>{t}</option>)}
                        <option value={NEW_TEAM}>+ New team…</option>
                      </select>
                    </td>
                    <td style={{ padding: "10px 14px" }}>
                      <AccessDropdown user={u} access={accessMap[String(u.id)]} options={accessOptions} disabled={busyId === u.id}
                        onSaved={(usr, acc) => {
                          setAccessMap(prev => ({ ...prev, [String(usr.id)]: acc }));
                          setToast(`Access saved for ${usr.email}`);
                        }} />
                    </td>
                    <td style={{ padding: "10px 14px" }}>
                      <AgentAccessSelect user={u} access={accessMap[String(u.id)]} options={accessOptions} disabled={busyId === u.id}
                        onSaved={(usr, acc) => {
                          setAccessMap(prev => ({ ...prev, [String(usr.id)]: acc }));
                          setToast(`Agent access saved for ${usr.email}`);
                        }} />
                    </td>
                    <td style={{ padding: "10px 14px" }}><StatusBadge status={u.status} /></td>
                    <td style={{ padding: "10px 14px" }}>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {u.email !== ROOT_ADMIN_EMAIL && u.status !== "inactive" && (
                          <button disabled={busyId === u.id} style={btnStyle("danger")} onClick={() => deactivate(u)}>Deactivate</button>
                        )}
                        {u.status === "inactive" && (
                          <button disabled={busyId === u.id} style={btnStyle("approve")} onClick={() => activate(u)}>Activate</button>
                        )}
                        {u.email !== ROOT_ADMIN_EMAIL && u.email !== session?.user?.email && (
                          <button disabled={busyId === u.id} style={btnStyle("danger")} onClick={() => { setDeleteTarget(u); setDeleteConfirmText(""); }}>Delete</button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Reject reason modal */}
      {rejectTarget && createPortal(
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.6)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000, padding: 16, fontFamily: "Poppins, system-ui, sans-serif" }}
          onClick={() => setRejectTarget(null)}>
          <div style={{ ...card, background: "#111827", padding: 22, width: "100%", maxWidth: 400 }} onClick={e => e.stopPropagation()}>
            <p style={{ fontSize: 15, fontWeight: 600, color: "var(--app-text)", margin: "0 0 4px" }}>Reject {rejectTarget.email}?</p>
            <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: "0 0 12px" }}>Optionally give a reason — it&apos;s emailed to the requester.</p>
            <textarea
              value={rejectReason} onChange={e => setRejectReason(e.target.value)} rows={3}
              placeholder="Reason (optional)"
              style={{ width: "100%", boxSizing: "border-box", fontSize: 13, padding: 10, borderRadius: 8, background: "var(--app-bg)", color: "var(--app-text)", border: "1px solid var(--app-border)", resize: "vertical" }}
            />
            <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 14 }}>
              <button style={btnStyle("neutral")} onClick={() => setRejectTarget(null)}>Cancel</button>
              <button style={btnStyle("reject")} onClick={confirmReject}>Confirm Reject</button>
            </div>
          </div>
        </div>
      , document.body)}
      {/* Delete confirmation modal — portalled to <body> so it is centred on screen, not on the scrolled page */}
      {deleteTarget && createPortal(
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.6)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000, padding: 16, fontFamily: "Poppins, system-ui, sans-serif" }}
          onClick={() => setDeleteTarget(null)}>
          <div style={{ ...card, background: "#111827", padding: 22, width: "100%", maxWidth: 420 }} onClick={e => e.stopPropagation()}>
            <p style={{ fontSize: 15, fontWeight: 600, color: "var(--app-text)", margin: "0 0 4px" }}>Delete {deleteTarget.email}?</p>
            <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: "0 0 12px" }}>
              This permanently removes the account, its permissions, and brand access. This cannot be undone.
              Type <strong>{deleteTarget.email}</strong> to confirm.
            </p>
            <input
              autoFocus value={deleteConfirmText} onChange={e => setDeleteConfirmText(e.target.value)}
              placeholder={deleteTarget.email}
              style={{ width: "100%", boxSizing: "border-box", fontSize: 13, padding: 10, borderRadius: 8, background: "var(--app-bg)", color: "var(--app-text)", border: "1px solid var(--app-border)" }}
            />
            <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 14 }}>
              <button style={btnStyle("neutral")} onClick={() => setDeleteTarget(null)}>Cancel</button>
              <button
                style={{ ...btnStyle("reject"), opacity: deleteConfirmed ? 1 : 0.5, cursor: deleteConfirmed ? "pointer" : "not-allowed" }}
                disabled={!deleteConfirmed}
                onClick={confirmDelete}
              >
                Delete Permanently
              </button>
            </div>
          </div>
        </div>
      , document.body)}
    </div>
  );
}
