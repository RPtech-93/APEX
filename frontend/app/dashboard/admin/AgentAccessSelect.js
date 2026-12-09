"use client";
// Admin → All Users → Agent access (2026-11-26): multi-select of every agent for one user.
// Saved as agent:<id> grants in rbac.db user_access (backend services/page_access.py) via the same
// POST /admin/users/<id>/access as the Access dropdown; the page/sales items are kept unchanged.
// A user may use an agent if: their role gets it (agent full_access_roles), their team is in the
// agent's teams, or it is ticked here. The backend enforces this (services/agents.py), not the UI.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

const PANEL_W = 300;
const text = { color: "var(--app-text)" };
const muted = { color: "var(--app-text-muted)" };

export function agentAccessSummary(acc, options) {
  if (!acc) return "…";
  const names = agentsOf(acc, options).map(a => a.name);
  if (!names.length) return "No agents";
  return names.join(", ");
}

// enabled agents this user can use, in config order
function agentsOf(acc, options) {
  const have = new Set([
    ...(acc?.role_agents || []), ...(acc?.team_agents || []),
    ...(acc?.items || []).filter(i => i.startsWith("agent:")).map(i => i.slice(6)),
  ]);
  return (options?.agents || []).filter(a => a.enabled && have.has(a.id));
}

export default function AgentAccessSelect({ user, access, options, onSaved, disabled }) {
  const btnRef = useRef(null);
  const panelRef = useRef(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ top: 0, left: 0, maxHeight: 360 });
  const [picked, setPicked] = useState([]);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");

  const roleAgents = new Set(access?.role_agents || []);
  const teamAgents = new Set(access?.team_agents || []);

  function place() {
    const r = btnRef.current?.getBoundingClientRect();
    if (!r) return;
    const vw = window.innerWidth, vh = window.innerHeight, gap = 6;
    const width = Math.min(PANEL_W, vw - 16);
    const left = Math.max(8, Math.min(r.right - width, vw - width - 8));
    const below = vh - r.bottom - gap - 8, above = r.top - gap - 8;
    if (below >= 260 || below >= above) setPos({ top: r.bottom + gap, left, width, maxHeight: Math.max(180, below) });
    else setPos({ bottom: vh - r.top + gap, left, width, maxHeight: Math.max(180, above) });
  }

  function toggleOpen() {
    if (open) { setOpen(false); return; }
    setPicked((access?.items || []).filter(i => i.startsWith("agent:")).map(i => i.slice(6)));
    setErr("");
    place();
    setOpen(true);
  }

  useLayoutEffect(() => { if (open) place(); }, [open]);
  useEffect(() => {
    if (!open) return;
    const onDown = e => {
      if (panelRef.current?.contains(e.target) || btnRef.current?.contains(e.target)) return;
      setOpen(false);
    };
    const onKey = e => { if (e.key === "Escape") setOpen(false); };
    const onMove = () => place();
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onMove);
    window.addEventListener("scroll", onMove, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onMove);
      window.removeEventListener("scroll", onMove, true);
    };
  }, [open]);

  const toggle = id => setPicked(prev => (prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]));

  async function save() {
    setSaving(true); setErr("");
    try {
      // keep every non-agent item (pages, sales) exactly as it is; replace only the agent grants
      const keep = (access?.items || []).filter(i => !i.startsWith("agent:"));
      const res = await fetch(`/api/admin/users/${user.id}/access`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [...keep, ...picked.map(id => `agent:${id}`)] }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) { setErr(data.error || "Could not save agent access."); setSaving(false); return; }
      onSaved?.(user, data.access);
      setOpen(false);
    } catch { setErr("Server error while saving agent access."); }
    setSaving(false);
  }

  const summary = agentAccessSummary(access, options);
  const list = options?.agents || [];

  return (
    <>
      <button ref={btnRef} type="button" disabled={disabled || !access} onClick={toggleOpen} aria-expanded={open} aria-haspopup="listbox"
        title={summary}
        style={{ display: "inline-flex", alignItems: "center", gap: 6, maxWidth: 220, fontSize: 12, fontWeight: 600, padding: "4px 8px", borderRadius: 6,
          background: "var(--app-bg)", ...text, border: "1px solid var(--app-border)", cursor: disabled || !access ? "default" : "pointer" }}>
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{summary}</span>
        <span aria-hidden style={{ ...muted, fontSize: 10, flexShrink: 0 }}>▾</span>
      </button>

      {open && createPortal(
        <div ref={panelRef} role="dialog" aria-label={`Agent access for ${user.email}`}
          style={{ position: "fixed", top: pos.top, bottom: pos.bottom, left: pos.left, width: pos.width, maxHeight: pos.maxHeight,
            display: "flex", flexDirection: "column", background: "#111827", border: "1px solid var(--app-border)", borderRadius: 12,
            boxShadow: "0 18px 40px rgba(0,0,0,0.45)", zIndex: 1000, fontFamily: "Poppins, system-ui, sans-serif" }}>
          <div style={{ padding: "12px 14px 10px" }}>
            <p style={{ ...text, fontSize: 13.5, fontWeight: 600, margin: 0 }}>Agent access</p>
            <p style={{ ...muted, fontSize: 11.5, margin: "2px 0 0", overflowWrap: "anywhere" }}>{user.full_name || user.email} · select one or more</p>
          </div>
          <div role="listbox" aria-multiselectable="true" style={{ overflowY: "auto", flex: "1 1 auto", padding: "8px 14px", borderTop: "1px solid var(--app-border)", display: "flex", flexDirection: "column", gap: 6 }}>
            {list.length === 0 && <p style={{ ...muted, fontSize: 12, margin: 0 }}>No agents configured.</p>}
            {list.map(a => {
              const viaRole = roleAgents.has(a.id), viaTeam = teamAgents.has(a.id);
              const fixed = viaRole || viaTeam || !a.enabled;
              const note = !a.enabled ? "switched off" : viaRole ? `via role ${user.role}` : viaTeam ? "via team" : "";
              return (
                <label key={a.id} role="option" aria-selected={viaRole || viaTeam || picked.includes(a.id)}
                  style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: fixed ? "default" : "pointer", opacity: fixed ? 0.75 : 1, ...text }}>
                  <input type="checkbox" disabled={fixed} checked={viaRole || viaTeam || picked.includes(a.id)} onChange={() => toggle(a.id)}
                    style={{ accentColor: "var(--app-purple)", width: 15, height: 15, margin: 0, flexShrink: 0 }} />
                  <span style={{ flex: 1 }}>{a.name}</span>
                  {note && <span style={{ ...muted, fontSize: 11 }}>{note}</span>}
                </label>
              );
            })}
          </div>
          {err && <p role="alert" style={{ fontSize: 12, color: "#f87171", margin: 0, padding: "8px 14px 0" }}>{err}</p>}
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", padding: "10px 14px 12px", borderTop: "1px solid var(--app-border)" }}>
            <button type="button" onClick={() => setOpen(false)}
              style={{ fontSize: 12, fontWeight: 600, padding: "6px 14px", borderRadius: 8, cursor: "pointer", background: "var(--app-purple-light)", color: "var(--app-purple)", border: "1px solid var(--app-purple-border)" }}>
              Cancel
            </button>
            <button type="button" onClick={save} disabled={saving}
              style={{ fontSize: 12, fontWeight: 600, padding: "6px 14px", borderRadius: 8, cursor: saving ? "default" : "pointer", background: "var(--pa)", color: "#fff", border: "1px solid transparent", opacity: saving ? 0.7 : 1 }}>
              {saving ? "Saving…" : "Save"}
            </button>
          </div>
        </div>
      , document.body)}
    </>
  );
}
