"use client";
import { useEffect, useState } from "react";
import {
  AvatarSVG, AvatarView, BACKGROUNDS, FACIAL_HAIR, GENDERS, GLASSES, HAIR_COLORS, HAIR_STYLES, OUTFITS, SKIN_TONES,
  presetFor, randomAvatar, saveMyAvatar, useMyAvatar,
} from "./Avatar";

function Section({ title, children }) {
  return (
    <div style={{ marginBottom: 16 }}>
      <p style={{ fontSize: 10.5, fontWeight: 700, letterSpacing: "0.1em", textTransform: "uppercase", color: "rgba(255,255,255,0.45)", margin: "0 0 8px" }}>{title}</p>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>{children}</div>
    </div>
  );
}

function Pill({ active, onClick, children }) {
  return (
    <button onClick={onClick}
      style={{ padding: "6px 12px", borderRadius: 99, fontSize: 12, fontWeight: 600, cursor: "pointer", fontFamily: "inherit",
        background: active ? "rgba(16,185,129,0.22)" : "rgba(255,255,255,0.05)",
        border: `1px solid ${active ? "#10b981" : "rgba(255,255,255,0.12)"}`, color: active ? "#6ee7b7" : "rgba(255,255,255,0.75)" }}>
      {children}
    </button>
  );
}

function Swatch({ color, active, onClick, title }) {
  return (
    <button onClick={onClick} title={title} aria-label={title}
      style={{ width: 28, height: 28, borderRadius: "50%", background: color, cursor: "pointer", padding: 0,
        border: active ? "2px solid #fff" : "2px solid rgba(255,255,255,0.15)", boxShadow: active ? "0 0 0 3px #10b981" : "none" }} />
  );
}

// Mounted only while open, so each opening starts from the saved avatar.
export default function AvatarPicker({ open, ...props }) {
  return open ? <PickerDialog {...props} /> : null;
}

function PickerDialog({ onClose, name, email }) {
  const current = useMyAvatar();
  const [cfg, setCfg] = useState(() => (current?.type ? { ...presetFor(current.gender || "male"), ...current } : presetFor("male")));
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    const onKey = e => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const set = patch => setCfg(c => ({ ...c, type: "person", ...patch }));
  const isPerson = cfg.type === "person";
  const styles = [...HAIR_STYLES].sort((a, b) => (a.for === cfg.gender ? 0 : 1) - (b.for === cfg.gender ? 0 : 1));

  async function save() {
    setSaving(true); setErr("");
    try { await saveMyAvatar(cfg); onClose(); }
    catch (e) { setErr(e.message); }
    finally { setSaving(false); }
  }

  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 200, background: "rgba(0,0,0,0.65)", backdropFilter: "blur(6px)", display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }}>
      <div onClick={e => e.stopPropagation()} role="dialog" aria-label="Choose your avatar"
        style={{ width: "100%", maxWidth: 720, maxHeight: "92dvh", overflowY: "auto", background: "rgba(6,20,14,0.96)", border: "1px solid rgba(16,185,129,0.3)", borderRadius: 18, boxShadow: "0 20px 60px rgba(0,0,0,0.6), 0 0 40px rgba(16,185,129,0.15)", color: "#fff", fontFamily: "inherit" }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "16px 20px", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
          <p style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>Choose your avatar</p>
          <button onClick={onClose} aria-label="Close" style={{ background: "none", border: "none", color: "rgba(255,255,255,0.5)", fontSize: 20, cursor: "pointer" }}>×</button>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 20, padding: 20 }}>
          {/* Preview */}
          <div style={{ flex: "0 0 180px", margin: "0 auto", display: "flex", flexDirection: "column", alignItems: "center", gap: 12 }}>
            <div style={{ borderRadius: "50%", padding: 4, background: "linear-gradient(135deg,#10b981,#065f46)", boxShadow: "0 0 30px rgba(16,185,129,0.35)" }}>
              <AvatarView live cfg={cfg} size={160} name={name} email={email} />
            </div>
            <button onClick={() => setCfg(randomAvatar(isPerson ? cfg.gender : undefined))}
              style={{ padding: "7px 14px", borderRadius: 10, fontSize: 12, fontWeight: 600, cursor: "pointer", background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.15)", color: "#fff", fontFamily: "inherit" }}>
              🎲 Surprise me
            </button>
            <div style={{ display: "flex", gap: 8 }}>
              <button onClick={() => setCfg({ type: "planet" })} title="Mini Apex planet"
                style={{ padding: 3, borderRadius: "50%", cursor: "pointer", background: "none", border: cfg.type === "planet" ? "2px solid #10b981" : "2px solid transparent" }}>
                <AvatarView cfg={{ type: "planet" }} size={38} />
              </button>
              <button onClick={() => setCfg({ type: "initials" })} title="Initials"
                style={{ padding: 3, borderRadius: "50%", cursor: "pointer", background: "none", border: cfg.type === "initials" ? "2px solid #10b981" : "2px solid transparent" }}>
                <AvatarView cfg={{ type: "initials" }} size={38} name={name} email={email} />
              </button>
            </div>
            <p style={{ fontSize: 10.5, color: "rgba(255,255,255,0.4)", margin: 0, textAlign: "center" }}>or use a mini planet / your initials</p>
          </div>

          {/* Controls */}
          <div style={{ flex: "1 1 320px", minWidth: 0 }}>
            <Section title="Gender">
              {GENDERS.map(g => (
                <Pill key={g.id} active={isPerson && cfg.gender === g.id}
                  onClick={() => setCfg(c => (c.type === "person" ? { ...presetFor(g.id), skin: c.skin, bg: c.bg, outfit: c.outfit } : presetFor(g.id)))}>
                  {g.label}
                </Pill>
              ))}
            </Section>

            <Section title="Hair style">
              {styles.map(h => (
                <button key={h.id} onClick={() => set({ hair: h.id })} title={h.label}
                  style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 3, padding: 4, borderRadius: 12, cursor: "pointer", fontFamily: "inherit",
                    background: isPerson && cfg.hair === h.id ? "rgba(16,185,129,0.2)" : "rgba(255,255,255,0.04)",
                    border: `1px solid ${isPerson && cfg.hair === h.id ? "#10b981" : "rgba(255,255,255,0.08)"}` }}>
                  <AvatarSVG cfg={{ ...presetFor(cfg.gender || "male"), ...(isPerson ? cfg : {}), hair: h.id, glasses: "none" }} size={46} />
                  <span style={{ fontSize: 9.5, color: "rgba(255,255,255,0.65)" }}>{h.label}</span>
                </button>
              ))}
            </Section>

            <Section title="Hair colour">
              {HAIR_COLORS.map(h => <Swatch key={h.id} color={h.hex} title={h.id} active={isPerson && cfg.hairColor === h.id} onClick={() => set({ hairColor: h.id })} />)}
            </Section>

            <Section title="Skin tone">
              {SKIN_TONES.map((s, i) => <Swatch key={s} color={s} title={`Tone ${i + 1}`} active={isPerson && cfg.skin === i} onClick={() => set({ skin: i })} />)}
            </Section>

            {cfg.gender !== "female" && (
              <Section title="Facial hair">
                {FACIAL_HAIR.map(f => <Pill key={f.id} active={isPerson && cfg.facialHair === f.id} onClick={() => set({ facialHair: f.id })}>{f.label}</Pill>)}
              </Section>
            )}

            <Section title="Glasses">
              {GLASSES.map(g => <Pill key={g.id} active={isPerson && cfg.glasses === g.id} onClick={() => set({ glasses: g.id })}>{g.label}</Pill>)}
            </Section>

            <Section title="Outfit">
              {OUTFITS.map(o => <Swatch key={o} color={o} title={o} active={isPerson && cfg.outfit === o} onClick={() => set({ outfit: o })} />)}
            </Section>

            <Section title="Background">
              {BACKGROUNDS.map(b => <Swatch key={b} color={b} title={b} active={isPerson && cfg.bg === b} onClick={() => set({ bg: b })} />)}
            </Section>
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", justifyContent: "flex-end", gap: 10, padding: "14px 20px", borderTop: "1px solid rgba(255,255,255,0.08)" }}>
          {err && <span style={{ color: "#f87171", fontSize: 12, marginRight: "auto" }}>{err}</span>}
          <button onClick={onClose} style={{ padding: "8px 16px", borderRadius: 10, fontSize: 13, fontWeight: 600, cursor: "pointer", background: "transparent", border: "1px solid rgba(255,255,255,0.15)", color: "rgba(255,255,255,0.7)", fontFamily: "inherit" }}>Cancel</button>
          <button onClick={save} disabled={saving}
            style={{ padding: "8px 18px", borderRadius: 10, fontSize: 13, fontWeight: 700, cursor: "pointer", background: "linear-gradient(135deg,#10b981,#047857)", border: "none", color: "#fff", opacity: saving ? 0.6 : 1, fontFamily: "inherit" }}>
            {saving ? "Saving…" : "Save avatar"}
          </button>
        </div>
      </div>
    </div>
  );
}
