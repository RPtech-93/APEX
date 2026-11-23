"use client";
import { Icon } from "@/lib/agentUi";
import { useState, useEffect, useCallback } from "react";
import { useRouter } from "next/navigation";
import PageWrapper from "@/components/PageWrapper";

const COLORS = [
  { label: "Purple", value: "#8b5cf6" },
  { label: "Blue",   value: "#3b82f6" },
  { label: "Green",  value: "#10b981" },
  { label: "Orange", value: "#f59e0b" },
  { label: "Red",    value: "#ef4444" },
  { label: "Pink",   value: "#ec4899" },
  { label: "Teal",   value: "#14b8a6" },
  { label: "Indigo", value: "#6366f1" },
];

function formatDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getDate()}/${d.getMonth() + 1}/${d.getFullYear()}`;
}

function hexToRgba(hex, a) {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${a})`;
}

export default function ProjectsPage() {
  const router = useRouter();
  const [projects, setProjects] = useState([]);
  const [loading,  setLoading]  = useState(true);
  const [creating, setCreating] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm]         = useState({ name: "", description: "", color: "#10b981" });
  const [deletingId, setDeletingId] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res  = await fetch("/api/projects", { credentials: "include" });
      const data = await res.json();
      setProjects(data.projects || []);
    } catch { setProjects([]); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function createProject(e) {
    e.preventDefault();
    if (!form.name.trim()) return;
    setCreating(true); setError("");
    try {
      const res  = await fetch("/api/projects", {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(form),
      });
      const data = await res.json();
      if (!data.ok) { setError(data.error || "Failed to create"); return; }
      setShowForm(false);
      setForm({ name: "", description: "", color: "#10b981" });
      router.push(`/dashboard/projects/${data.project.id}`);
    } catch { setError("Network error"); }
    finally { setCreating(false); }
  }

  async function deleteProject(pid, e) {
    e.stopPropagation();
    if (!confirm("Delete this project and all its files?")) return;
    setDeletingId(pid);
    try {
      await fetch(`/api/projects/${pid}`, { method: "DELETE", credentials: "include" });
      setProjects(prev => prev.filter(p => p.id !== pid));
    } catch { setError("Delete failed"); }
    finally { setDeletingId(null); }
  }

  return (
    <PageWrapper>
      <style>{`
        @keyframes fadeUp{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
        @keyframes spin{to{transform:rotate(360deg)}}
        .proj-card:hover{transform:translateY(-2px);box-shadow:0 8px 28px rgba(0,0,0,0.1)!important}
        .proj-del:hover{color:#dc2626!important;background:#fef2f2!important;border-color:#fecaca!important}
        .color-dot:hover{transform:scale(1.25)}
      `}</style>

      <div style={{ maxWidth: 1100, width: "100%", margin: "0 auto", animation: "fadeUp 0.22s ease" }}>

        {/* Header */}
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 28, flexWrap: "wrap", gap: 12 }}>
          <div>
            <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>Projects</h1>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "4px 0 0" }}>
              {projects.length} project{projects.length !== 1 ? "s" : ""} · Your personal AI workspaces
            </p>
          </div>
          <button onClick={() => { setShowForm(true); setError(""); }}
            style={{ height: 38, padding: "0 20px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 9, fontSize: 13, fontWeight: 600, cursor: "pointer", display: "flex", alignItems: "center", gap: 7 }}>
            <span style={{ fontSize: 16, lineHeight: 1 }}>+</span> New Project
          </button>
        </div>

        {error && (
          <div style={{ background: "#fef2f2", border: "1px solid #fecaca", borderRadius: 10, padding: "10px 16px", color: "#dc2626", fontSize: 13, marginBottom: 16, display: "flex", justifyContent: "space-between" }}>
            {error}
            <button onClick={() => setError("")} style={{ background: "none", border: "none", cursor: "pointer", color: "#dc2626", fontWeight: 700 }}>✕</button>
          </div>
        )}

        {/* Create Project modal */}
        {showForm && (
          <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.45)", zIndex: 1000, display: "flex", alignItems: "center", justifyContent: "center", padding: 20 }}
            onClick={e => { if (e.target === e.currentTarget) setShowForm(false); }}>
            <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 18, padding: "28px 28px 24px", width: "calc(100vw - 32px)", maxWidth: 440, boxShadow: "0 20px 60px rgba(0,0,0,0.25)" }}>
              <h2 style={{ margin: "0 0 20px", fontSize: 17, fontWeight: 700, color: "var(--app-text)" }}>Create Project</h2>
              <form onSubmit={createProject}>
                <label style={{ fontSize: 12, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.06em", display: "block", marginBottom: 6 }}>Name *</label>
                <input
                  value={form.name} onChange={e => setForm(p => ({ ...p, name: e.target.value }))}
                  placeholder="e.g. Q3 Sales Analysis"
                  maxLength={60} autoFocus required
                  style={{ width: "100%", padding: "10px 13px", borderRadius: 9, border: "1px solid var(--app-border)", background: "var(--app-bg)", color: "var(--app-text)", fontSize: 14, boxSizing: "border-box", outline: "none", marginBottom: 14 }}
                />
                <label style={{ fontSize: 12, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.06em", display: "block", marginBottom: 6 }}>Description</label>
                <input
                  value={form.description} onChange={e => setForm(p => ({ ...p, description: e.target.value }))}
                  placeholder="Optional — what this project is for"
                  maxLength={120}
                  style={{ width: "100%", padding: "10px 13px", borderRadius: 9, border: "1px solid var(--app-border)", background: "var(--app-bg)", color: "var(--app-text)", fontSize: 14, boxSizing: "border-box", outline: "none", marginBottom: 14 }}
                />
                <label style={{ fontSize: 12, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.06em", display: "block", marginBottom: 10 }}>Color</label>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 22 }}>
                  {COLORS.map(c => (
                    <button key={c.value} type="button" className="color-dot" onClick={() => setForm(p => ({ ...p, color: c.value }))}
                      title={c.label}
                      style={{ width: 28, height: 28, borderRadius: "50%", background: c.value, border: form.color === c.value ? "3px solid var(--app-text)" : "3px solid transparent", cursor: "pointer", transition: "transform 0.15s", flexShrink: 0 }} />
                  ))}
                </div>
                <div style={{ display: "flex", gap: 10 }}>
                  <button type="button" onClick={() => setShowForm(false)}
                    style={{ flex: 1, height: 40, borderRadius: 9, border: "1px solid var(--app-border)", background: "none", color: "var(--app-text-muted)", fontSize: 14, cursor: "pointer" }}>
                    Cancel
                  </button>
                  <button type="submit" disabled={creating || !form.name.trim()}
                    style={{ flex: 2, height: 40, borderRadius: 9, border: "none", background: form.color, color: "#fff", fontSize: 14, fontWeight: 600, cursor: creating ? "wait" : "pointer", opacity: creating ? 0.7 : 1 }}>
                    {creating ? "Creating…" : "Create Project"}
                  </button>
                </div>
              </form>
            </div>
          </div>
        )}

        {/* Project grid */}
        {loading ? (
          <div style={{ textAlign: "center", padding: "4rem", color: "var(--app-text-muted)" }}>
            <svg width="28" height="28" viewBox="0 0 24 24" fill="none" style={{ animation: "spin 0.8s linear infinite", marginBottom: 12 }}>
              <circle cx="12" cy="12" r="10" stroke="var(--app-purple)" strokeWidth="2.5" strokeOpacity="0.2"/>
              <path d="M12 2a10 10 0 0 1 10 10" stroke="var(--app-purple)" strokeWidth="2.5" strokeLinecap="round"/>
            </svg>
            <p style={{ margin: 0, fontSize: 13 }}>Loading projects…</p>
          </div>
        ) : projects.length === 0 ? (
          <div style={{ textAlign: "center", padding: "4rem 2rem", background: "var(--app-card)", border: "2px dashed var(--app-border)", borderRadius: 20 }}>
            <div style={{ display: "flex", justifyContent: "center", color: "#10b981", marginBottom: 14 }}><Icon name="folder" size={40} strokeWidth={1.5} /></div>
            <p style={{ fontSize: 16, fontWeight: 700, margin: "0 0 8px", color: "var(--app-text)" }}>No projects yet</p>
            <p style={{ fontSize: 13, margin: "0 0 20px", color: "var(--app-text-muted)" }}>
              Create a project to organize files and chat with AI — all in one place.
            </p>
            <button onClick={() => setShowForm(true)}
              style={{ height: 38, padding: "0 22px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 9, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>
              + Create your first project
            </button>
          </div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill,minmax(min(280px,100%),1fr))", gap: 16 }}>
            {projects.map(p => (
              <div key={p.id} className="proj-card"
                onClick={() => router.push(`/dashboard/projects/${p.id}`)}
                style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 16, padding: "20px 20px 16px", cursor: "pointer", transition: "transform 0.18s, box-shadow 0.18s", position: "relative", overflow: "hidden" }}>
                {/* Color top strip */}
                <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: 4, background: "#10b981", borderRadius: "16px 16px 0 0" }} />

                <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10, marginTop: 4 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 11, minWidth: 0 }}>
                    <div style={{ width: 40, height: 40, borderRadius: 12, background: hexToRgba("#10b981", 0.15), display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                      <span style={{ display: "flex", color: "#10b981" }}><Icon name="folder" size={20} /></span>
                    </div>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontWeight: 700, fontSize: 14.5, color: "var(--app-text)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{p.name}</div>
                      {p.description && (
                        <div style={{ fontSize: 12, color: "var(--app-text-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", marginTop: 1 }}>{p.description}</div>
                      )}
                    </div>
                  </div>
                  <button className="proj-del" onClick={e => deleteProject(p.id, e)} disabled={deletingId === p.id}
                    title="Delete project"
                    style={{ width: 28, height: 28, border: "1px solid var(--app-border)", borderRadius: 7, background: "var(--app-card)", color: "var(--app-text-muted)", cursor: "pointer", fontSize: 13, display: "flex", alignItems: "center", justifyContent: "center", transition: "all 0.15s", flexShrink: 0 }}>
                    {deletingId === p.id ? (
                      <svg width="11" height="11" viewBox="0 0 24 24" fill="none" style={{ animation: "spin 0.8s linear infinite" }}><circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="2.5" strokeOpacity="0.2"/><path d="M12 2a10 10 0 0 1 10 10" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"/></svg>
                    ) : "✕"}
                  </button>
                </div>

                <div style={{ display: "flex", gap: 12, marginTop: 16, paddingTop: 12, borderTop: "1px solid var(--app-border)" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                    <span style={{ display: "flex", color: "var(--app-text-muted)" }}><Icon name="file" size={14} /></span>
                    <span style={{ fontSize: 12, color: "var(--app-text-muted)", fontWeight: 600 }}>{p.file_count ?? 0} file{(p.file_count ?? 0) !== 1 ? "s" : ""}</span>
                  </div>
                  <span style={{ color: "var(--app-border)", fontSize: 12 }}>·</span>
                  <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>Created {formatDate(p.created)}</span>
                  <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 4, fontSize: 12, color: "#10b981", fontWeight: 600 }}>
                    Open →
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </PageWrapper>
  );
}
