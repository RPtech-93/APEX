"use client";
// Admin → All Users → Access: which pages and agents one user may open (backend services/page_access.py).
// Sales Intelligence: no access / all brands / assigned brands only (+ the brand picker).
// Tools: My Files, PDF Extractor, Inventory Hub. Agents: any agent, on top of the user's team.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

const PANEL_W = 340;
const text = { color: "var(--app-text)" };
const muted = { color: "var(--app-text-muted)" };

export function accessSummary(acc, options) {
  if (!acc) return "…";
  if (acc.all) return "Full access (role)";
  const items = acc.items || [];
  const parts = [];
  if (items.includes("sales:all")) parts.push("Sales: all brands");
  else if (items.includes("sales:brands")) parts.push("Sales: own brands");
  const tools = items.filter(i => i.startsWith("page:")).length;
  if (tools) parts.push(`${tools} tool${tools > 1 ? "s" : ""}`);
  const agents = new Set([...items.filter(i => i.startsWith("agent:")).map(i => i.slice(6)), ...(acc.team_agents || [])]);
  const enabledAgents = (options?.agents || []).filter(a => a.enabled && agents.has(a.id)).length;
  if (enabledAgents) parts.push(`${enabledAgents} agent${enabledAgents > 1 ? "s" : ""}`);
  return parts.length ? parts.join(" · ") : "No extra access";
}

function Section({ title, children }) {
  return (
    <div style={{ padding: "10px 14px", borderTop: "1px solid var(--app-border)" }}>
      <p style={{ ...muted, fontSize: 10.5, fontWeight: 700, textTransform: "uppercase", letterSpacing: 0.4, margin: "0 0 6px" }}>{title}</p>
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>{children}</div>
    </div>
  );
}

function Choice({ type, checked, disabled, onChange, label, note }) {
  return (
    <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.75 : 1, ...text }}>
      <input type={type} checked={checked} disabled={disabled} onChange={onChange}
        style={{ accentColor: "var(--app-purple)", width: 15, height: 15, margin: 0, flexShrink: 0 }} />
      <span style={{ minWidth: 0 }}>{label}</span>
      {note && <span style={{ ...muted, fontSize: 11, marginLeft: "auto", flexShrink: 0 }}>{note}</span>}
    </label>
  );
}

function BrandPicker({ userId, brands, setBrands }) {
  const [catalog, setCatalog] = useState(null);
  const [q, setQ] = useState("");
  useEffect(() => {
    let off = false;
    fetch("/api/admin/brand-catalog", { cache: "no-store" }).then(r => r.json())
      .then(d => { if (!off) setCatalog(d.brands || []); }).catch(() => { if (!off) setCatalog([]); });
    return () => { off = true; };
  }, [userId]);
  const names = useMemo(() => Object.fromEntries((catalog || []).map(b => [b.code, b.name])), [catalog]);
  const matches = useMemo(() => {
    const t = q.trim().toLowerCase();
    if (!t || !catalog) return [];
    return catalog.filter(b => !brands.includes(b.code) &&
      (b.code.toLowerCase().includes(t) || String(b.name).toLowerCase().includes(t))).slice(0, 8);
  }, [q, catalog, brands]);

  return (
    <div style={{ margin: "4px 0 2px 23px" }}>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginBottom: 6 }}>
        {brands.length === 0 && <span style={{ fontSize: 11.5, color: "#f59e0b" }}>No brand assigned yet — add at least one.</span>}
        {brands.map(code => (
          <span key={code} style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 11, fontWeight: 600, padding: "2px 4px 2px 8px",
            borderRadius: 99, background: "var(--app-purple-light)", color: "var(--app-purple)", border: "1px solid var(--app-purple-border)" }}>
            {names[code] && names[code] !== code ? `${names[code]} (${code})` : code}
            <button type="button" aria-label={`Remove ${code}`} onClick={() => setBrands(brands.filter(b => b !== code))}
              style={{ background: "transparent", border: "none", color: "inherit", cursor: "pointer", padding: "0 3px", fontSize: 12, lineHeight: 1 }}>×</button>
          </span>
        ))}
      </div>
      <input value={q} onChange={e => setQ(e.target.value)} placeholder={catalog ? "Search brand to add…" : "Loading brands…"}
        disabled={!catalog}
        style={{ width: "100%", boxSizing: "border-box", fontSize: 12.5, padding: "6px 9px", borderRadius: 7, background: "var(--app-bg)", ...text, border: "1px solid var(--app-border)" }} />
      {matches.length > 0 && (
        <div style={{ marginTop: 4, border: "1px solid var(--app-border)", borderRadius: 7, overflow: "hidden" }}>
          {matches.map(b => (
            <button key={b.code} type="button" onClick={() => { setBrands([...brands, b.code].sort()); setQ(""); }}
              style={{ display: "flex", justifyContent: "space-between", width: "100%", gap: 8, textAlign: "left", fontSize: 12.5, padding: "6px 9px",
                background: "transparent", border: "none", borderBottom: "1px solid var(--app-border)", cursor: "pointer", ...text }}>
              <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{b.name}</span>
              <span style={{ ...muted, flexShrink: 0 }}>{b.code}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function AccessDropdown({ user, access, options, onSaved, disabled }) {
  const btnRef = useRef(null);
  const panelRef = useRef(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ top: 0, left: 0, maxHeight: 400 });
  const [items, setItems] = useState([]);
  const [brands, setBrands] = useState([]);
  const [brandsLoaded, setBrandsLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");

  const isAll = !!access?.all;
  const teamAgents = new Set(access?.team_agents || []);
  const sales = items.includes("sales:all") ? "all" : items.includes("sales:brands") ? "brands" : "";

  function place() {
    const r = btnRef.current?.getBoundingClientRect();
    if (!r) return;
    const vw = window.innerWidth, vh = window.innerHeight, gap = 6;
    const width = Math.min(PANEL_W, vw - 16);
    const left = Math.max(8, Math.min(r.right - width, vw - width - 8));
    const below = vh - r.bottom - gap - 8, above = r.top - gap - 8;
    if (below >= 320 || below >= above) setPos({ top: r.bottom + gap, left, width, maxHeight: Math.max(200, below) });
    else setPos({ bottom: vh - r.top + gap, left, width, maxHeight: Math.max(200, above) });
  }

  function toggleOpen() {
    if (open) { setOpen(false); return; }
    setItems(access?.items || []);
    setErr(""); setBrandsLoaded(false); setBrands([]);
    fetch(`/api/admin/users/${user.id}/brands`, { cache: "no-store" }).then(r => r.json())
      .then(d => { setBrands([...(d.assigned || [])].sort()); setBrandsLoaded(true); }).catch(() => setBrandsLoaded(true));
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

  const toggle = item => setItems(prev => (prev.includes(item) ? prev.filter(i => i !== item) : [...prev, item]));
  const setSales = mode => setItems(prev => [...prev.filter(i => !i.startsWith("sales:")), ...(mode ? [`sales:${mode}`] : [])]);

  async function save() {
    if (sales === "brands" && brandsLoaded && brands.length === 0) {
      setErr("Add at least one brand for “Assigned brands only”, or pick another Sales option.");
      return;
    }
    setSaving(true); setErr("");
    try {
      const body = { items };
      if (sales === "brands" && brandsLoaded) body.brands = brands;
      const res = await fetch(`/api/admin/users/${user.id}/access`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) { setErr(data.error || "Could not save access."); setSaving(false); return; }
      onSaved?.(user, data.access);
      setOpen(false);
    } catch { setErr("Server error while saving access."); }
    setSaving(false);
  }

  const summary = accessSummary(access, options);

  return (
    <>
      <button ref={btnRef} type="button" disabled={disabled || !access} onClick={toggleOpen} aria-expanded={open} aria-haspopup="dialog"
        title="Pages and agents this user can open"
        style={{ display: "inline-flex", alignItems: "center", gap: 6, maxWidth: 220, fontSize: 12, fontWeight: 600, padding: "4px 8px", borderRadius: 6,
          background: "var(--app-bg)", ...text, border: "1px solid var(--app-border)", cursor: disabled || !access ? "default" : "pointer" }}>
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{summary}</span>
        <span aria-hidden style={{ ...muted, fontSize: 10, flexShrink: 0 }}>▾</span>
      </button>

      {open && createPortal(
        <div ref={panelRef} role="dialog" aria-label={`Access for ${user.email}`}
          style={{ position: "fixed", top: pos.top, bottom: pos.bottom, left: pos.left, width: pos.width, maxHeight: pos.maxHeight,
            display: "flex", flexDirection: "column", background: "#111827", border: "1px solid var(--app-border)", borderRadius: 12,
            boxShadow: "0 18px 40px rgba(0,0,0,0.45)", zIndex: 1000, fontFamily: "Poppins, system-ui, sans-serif" }}>
          <div style={{ padding: "12px 14px 10px" }}>
            <p style={{ ...text, fontSize: 13.5, fontWeight: 600, margin: 0 }}>Access</p>
            <p style={{ ...muted, fontSize: 11.5, margin: "2px 0 0", overflowWrap: "anywhere" }}>{user.full_name || user.email}</p>
          </div>

          <div style={{ overflowY: "auto", flex: "1 1 auto" }}>
            {isAll ? (
              <div style={{ padding: "10px 14px", borderTop: "1px solid var(--app-border)", fontSize: 12.5, ...muted }}>
                Role <strong style={text}>{user.role}</strong> already opens every page and agent, with Sales for all brands.
                Change the role to employee to choose access item by item.
              </div>
            ) : (
              <>
                <Section title="Sales Intelligence">
                  <Choice type="radio" checked={sales === ""} onChange={() => setSales("")} label="No access" />
                  <Choice type="radio" checked={sales === "all"} onChange={() => setSales("all")} label="All brands" />
                  <Choice type="radio" checked={sales === "brands"} onChange={() => setSales("brands")} label="Assigned brands only" />
                  {sales === "brands" && (brandsLoaded
                    ? <BrandPicker userId={user.id} brands={brands} setBrands={setBrands} />
                    : <p style={{ ...muted, fontSize: 11.5, margin: "2px 0 0 23px" }}>Loading brands…</p>)}
                </Section>

                <Section title="Tools">
                  {(options?.pages || []).map(p => (
                    <Choice key={p.id} type="checkbox" checked={items.includes(`page:${p.id}`)} onChange={() => toggle(`page:${p.id}`)} label={p.label} />
                  ))}
                </Section>

                <Section title="Agents">
                  {(options?.agents || []).length === 0 && <p style={{ ...muted, fontSize: 12, margin: 0 }}>No agents configured.</p>}
                  {(options?.agents || []).map(a => {
                    const viaTeam = teamAgents.has(a.id);
                    return (
                      <Choice key={a.id} type="checkbox" disabled={viaTeam || !a.enabled}
                        checked={viaTeam || items.includes(`agent:${a.id}`)} onChange={() => toggle(`agent:${a.id}`)}
                        label={a.name} note={!a.enabled ? "switched off" : viaTeam ? "via team" : ""} />
                    );
                  })}
                </Section>
              </>
            )}
          </div>

          {err && <p role="alert" style={{ fontSize: 12, color: "#f87171", margin: 0, padding: "8px 14px 0" }}>{err}</p>}
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", padding: "10px 14px 12px", borderTop: "1px solid var(--app-border)" }}>
            <button type="button" onClick={() => setOpen(false)}
              style={{ fontSize: 12, fontWeight: 600, padding: "6px 14px", borderRadius: 8, cursor: "pointer", background: "var(--app-purple-light)", color: "var(--app-purple)", border: "1px solid var(--app-purple-border)" }}>
              {isAll ? "Close" : "Cancel"}
            </button>
            {!isAll && (
              <button type="button" onClick={save} disabled={saving}
                style={{ fontSize: 12, fontWeight: 600, padding: "6px 14px", borderRadius: 8, cursor: saving ? "default" : "pointer", background: "var(--pa)", color: "#fff", border: "1px solid transparent", opacity: saving ? 0.7 : 1 }}>
                {saving ? "Saving…" : "Save"}
              </button>
            )}
          </div>
        </div>
      , document.body)}
    </>
  );
}
