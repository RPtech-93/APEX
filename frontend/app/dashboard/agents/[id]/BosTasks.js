"use client";
// BOS Agent "Tasks" side panel (2026-12-09 redesign; first version 2026-12-08).
// Chat is the main view; this panel sits on the RIGHT of the chat (slide-over on phones).
// Apex asks one question at a time, the user clicks an option. The task tree comes from
// agents_config.yaml (recon -> guided_tasks); built-in flows:
//   stock_recon   -> brand -> daily time -> mail to -> confirm  (backend services/bos_tasks.py)
//   vendor_ledger -> "coming soon" (no manual Excel; SAP ledger + Outlook statement auto-fetch to be built)
// Below the questions: "My daily recons" as cards (next run, last result, run now / pause / delete).
import { useEffect, useState } from "react";
import { useSession } from "next-auth/react";
import { useChatChannel } from "@/app/providers";

const API = "/api/agents/recon/tasks";
const TIMES = ["06:00", "07:00", "08:00", "09:00", "10:00"];
const STEPS = ["Brand", "Time", "Mail", "Confirm"];
const STEP_OF = { brand: 0, time: 1, mail: 2, confirm: 3, done: 4 };

async function call(path, opts = {}) {
  const r = await fetch(`${API}${path}`, { cache: "no-store", credentials: "include",
    headers: opts.body ? { "Content-Type": "application/json" } : undefined, ...opts });
  const d = await r.json().catch(() => ({ error: "Server error" }));
  if (!r.ok && !d.error) d.error = `Error ${r.status}`;
  return d;
}

// "Today 07:00" / "Tomorrow 07:00" in IST for a daily HH:MM schedule
function nextRun(at) {
  const now = new Date(Date.now() + 330 * 60000);                    // IST wall clock in UTC fields
  const hm = `${String(now.getUTCHours()).padStart(2, "0")}:${String(now.getUTCMinutes()).padStart(2, "0")}`;
  return `${hm < at ? "Today" : "Tomorrow"} ${at}`;
}

export default function BosTasks({ agent, onGoToChat }) {
  const { data: session } = useSession();
  const me = (session?.user?.email || "").toLowerCase();
  const chat = useChatChannel(`agent:${agent.id}`);
  const tree = agent.guided_tasks || [];

  // steps: [{ q, a }] already answered; `node` = where we are now
  const [steps, setSteps] = useState([]);
  const [node, setNode] = useState({ kind: "menu", question: "What should I take care of?", options: tree });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [draft, setDraft] = useState({});           // brand / at / mail_to
  const [text, setText] = useState("");
  const [schedules, setSchedules] = useState(null);
  const [note, setNote] = useState("");
  const [running, setRunning] = useState({});       // schedule id -> true while a manual run is in flight

  const loadSchedules = () => call("/schedules").then(d => setSchedules(d.schedules || []));
  useEffect(() => { loadSchedules(); }, []);

  function answer(q, a, next) { setSteps(s => [...s, { q, a }]); setErr(""); setText(""); setNode(next); }
  function restart() { setSteps([]); setDraft({}); setErr(""); setText(""); setNote("");
    setNode({ kind: "menu", question: "What should I take care of?", options: tree }); }

  function pickOption(opt) {
    if (opt.options) return answer(node.question, opt.label, { kind: "menu", question: opt.question || "Choose one:", options: opt.options });
    if (opt.prompt) { chat.setInput(opt.prompt); onGoToChat?.(); return; }
    if (opt.flow === "stock_recon")
      return answer(node.question, opt.label, { kind: "brand", question: "Which brand? (HP, Dell, Lenovo, Asus…)" });
    if (opt.flow === "vendor_ledger") return answer(node.question, opt.label, { kind: "vendor_soon" });
  }

  async function checkBrand(q) {
    if (!q.trim()) return;
    setBusy(true); setErr("");
    const d = await call(`/brands?q=${encodeURIComponent(q.trim())}`);
    setBusy(false);
    if (d.error) { setErr(d.error); setNode(n => ({ ...n, candidates: d.candidates || [] })); return; }
    setDraft(x => ({ ...x, brand: d.arg, brandLabel: d.label, codes: d.codes, related: d.related }));
    answer(node.question, `${d.label} (${(d.codes || []).join(", ")})`,
      { kind: "time", question: "Run it every day at? I check the previous day, so 05:00 or later." });
  }

  function pickTime(t) {
    if (!/^\d{2}:\d{2}$/.test(t) || t < "05:00") { setErr("Choose 05:00 or later."); return; }
    setDraft(x => ({ ...x, at: t, mail_to: me }));
    answer(node.question, `Daily at ${t}`, { kind: "mail", question: "Who gets the result (summary + Excel)?" });
  }

  function pickMail(v) {
    const list = v.split(/[,;\s]+/).map(s => s.trim().toLowerCase()).filter(Boolean);
    const bad = list.find(m => !m.endsWith("@rptechindia.com"));
    if (!list.length || bad) { setErr(bad ? `${bad}: only @rptechindia.com addresses.` : "Add at least one address."); return; }
    setDraft(x => ({ ...x, mail_to: list.join(", ") }));
    answer(node.question, list.length === 1 && list[0] === me ? "Only me" : list.join(", "),
      { kind: "confirm", question: "Here is the plan. Shall I schedule it?" });
  }

  async function confirm() {
    setBusy(true); setErr("");
    const d = await call("/schedules", { method: "POST", body: JSON.stringify({ brand: draft.brand, at: draft.at, mail_to: draft.mail_to }) });
    setBusy(false);
    if (d.error) { setErr(d.error); return; }
    setDraft(x => ({ ...x, saved: d.schedule }));
    answer("Shall I schedule it?", "Yes, schedule it", { kind: "done" });
    loadSchedules();
  }

  async function runNow(s) {
    setNote(""); setRunning(r => ({ ...r, [s.id]: true }));
    const d = await call(`/schedules/${s.id}/run`, { method: "POST" });
    setNote(d.error ? d.error : `Running ${s.brand_label} recon for yesterday. Mail to ${(d.mail_to || s.mail_to || []).join(", ")} in 1–2 min.`);
    if (d.error) setRunning(r => ({ ...r, [s.id]: false }));
    setTimeout(() => { setRunning(r => ({ ...r, [s.id]: false })); loadSchedules(); }, 90000);
  }
  async function toggle(s) { await call(`/schedules/${s.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !s.enabled }) }); loadSchedules(); }
  async function remove(s) {
    if (!window.confirm(`Stop and delete the daily ${s.brand_label} recon?`)) return;
    await call(`/schedules/${s.id}`, { method: "DELETE" }); loadSchedules();
  }

  const step = STEP_OF[node.kind];
  const active = (schedules || []).filter(s => s.enabled).length;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14, padding: "14px 14px 28px" }}>
      <style>{CSS}</style>

      {/* agent status header */}
      <div className="bt-head">
        <div className="bt-orb"><span /></div>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 14, fontWeight: 700, color: "var(--app-text)" }}>BOS Agent · Tasks</div>
          <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", display: "flex", gap: 10, flexWrap: "wrap", marginTop: 2 }}>
            <span><i className="bt-dot" /> SAP live</span>
            <span>{active} daily task{active === 1 ? "" : "s"} active</span>
          </div>
        </div>
      </div>

      {/* guided flow */}
      <section className="bt-card">
        <div className="bt-label">New task</div>
        {step !== undefined && (
          <div className="bt-steps">
            {STEPS.map((l, i) => (
              <div key={l} className={`bt-step ${i < step ? "done" : i === step ? "now" : ""}`}>
                <span>{i < step ? "✓" : i + 1}</span>{l}
              </div>
            ))}
          </div>
        )}

        {steps.map((s, i) => (
          <div key={i}>
            <Bubble>{s.q}</Bubble>
            <Mine>{s.a}</Mine>
          </div>
        ))}

        {node.kind === "menu" && (
          <>
            <Bubble>{node.question}</Bubble>
            <Options>
              {node.options.map(o => <Opt key={o.id} label={o.label} desc={o.description} onClick={() => pickOption(o)}
                soon={o.flow === "vendor_ledger"} />)}
            </Options>
          </>
        )}

        {node.kind === "brand" && (
          <>
            <Bubble>{node.question}</Bubble>
            <Row>
              <input autoFocus value={text} onChange={e => setText(e.target.value)} onKeyDown={e => e.key === "Enter" && checkBrand(text)}
                placeholder="Brand name" className="bt-input" />
              <Btn primary disabled={busy || !text.trim()} onClick={() => checkBrand(text)}>{busy ? "Checking SAP…" : "Next"}</Btn>
            </Row>
            {node.candidates?.length > 0 && (
              <Options>{node.candidates.map(c => <Opt key={c} label={c} onClick={() => { setText(c); checkBrand(c); }} />)}</Options>
            )}
          </>
        )}

        {node.kind === "time" && (
          <>
            <Bubble>{node.question}</Bubble>
            <div className="bt-chips">{TIMES.map(t => <button key={t} className="bt-chip" onClick={() => pickTime(t)}>{t}</button>)}</div>
            <Row>
              <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>Other:</span>
              <input type="time" value={text} onChange={e => setText(e.target.value)} className="bt-input" style={{ maxWidth: 120 }} />
              <Btn primary disabled={!text} onClick={() => pickTime(text)}>Next</Btn>
            </Row>
          </>
        )}

        {node.kind === "mail" && (
          <>
            <Bubble>{node.question}</Bubble>
            <Options><Opt label="Only me" desc={me} onClick={() => pickMail(me)} /></Options>
            <Row>
              <input value={text} onChange={e => setText(e.target.value)} placeholder="name@rptechindia.com, …" className="bt-input" />
              <Btn primary disabled={!text.trim()} onClick={() => pickMail(text)}>Next</Btn>
            </Row>
          </>
        )}

        {node.kind === "confirm" && (
          <>
            <Bubble>{node.question}</Bubble>
            <div className="bt-plan">
              <PlanStep n="1" t={`Read ${draft.brandLabel} stock from SAP`} d={`${(draft.codes || []).join(", ")} · previous day`} />
              <PlanStep n="2" t="Reconcile" d="Opening + purchase − sales − closing, per SKU" />
              <PlanStep n="3" t="Build the Excel report" d="Summary + mismatch SKUs with reasons" />
              <PlanStep n="4" t={`Mail it every day at ${draft.at} IST`} d={draft.mail_to} last />
            </div>
            {draft.related?.length > 0 && <p style={{ fontSize: 11.5, color: "var(--app-text-muted)", margin: "6px 0 0" }}>
              Not included (separate brands in SAP): {draft.related.join("; ")}.</p>}
            <Row style={{ marginTop: 10 }}>
              <Btn primary disabled={busy} onClick={confirm}>{busy ? "Saving…" : "Confirm"}</Btn>
              <Btn onClick={restart}>Start over</Btn>
            </Row>
          </>
        )}

        {node.kind === "done" && draft.saved && (
          <>
            <Bubble>
              Scheduled ✓ Every day at <b>{draft.saved.at}</b> I'll run the <b>{draft.saved.brand_label}</b> stock recon for the
              previous day and mail it to {draft.saved.mail_to.join(", ")}.
            </Bubble>
            <Options>
              <Opt label="Run it once now" desc="Yesterday, mailed in 1–2 min" onClick={() => runNow(draft.saved)} />
              <Opt label="New task" onClick={restart} />
            </Options>
          </>
        )}

        {node.kind === "vendor_soon" && (
          <Bubble>
            Vendor ledger recon is being set up. I'll fetch <b>our SAP vendor ledger</b> and the <b>vendor's statement
            from Outlook</b> myself. No Excel upload needed.
          </Bubble>
        )}

        {err && <p className="bt-err">{err}</p>}
        {steps.length > 0 && node.kind !== "done" && node.kind !== "confirm" && (
          <button onClick={restart} className="bt-link" style={{ marginTop: 6 }}>Start over</button>
        )}
      </section>

      {/* my schedules */}
      <section>
        <div className="bt-label" style={{ margin: "4px 2px 8px" }}>My daily recons</div>
        {note && <p style={{ fontSize: 12, color: "var(--app-purple)", margin: "0 2px 8px" }}>{note}</p>}
        {schedules === null ? <p className="bt-muted">Loading…</p> : schedules.length === 0 ? (
          <p className="bt-muted">None yet. Pick Reconciliation → Stock recon above.</p>
        ) : schedules.map(s => {
          const ok = /^TALLY$/.test(s.last_status || ""), bad = /fail|error|not sent/i.test(s.last_status || "");
          return (
            <div key={s.id} className={`bt-sched ${s.enabled ? "" : "off"}`}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "baseline" }}>
                <b style={{ fontSize: 13.5, color: "var(--app-text)" }}>{s.brand_label} stock recon</b>
                <span className={`bt-pill ${running[s.id] ? "run" : s.enabled ? "on" : ""}`}>
                  {running[s.id] ? "Running…" : s.enabled ? "Active" : "Paused"}</span>
              </div>
              <div className="bt-meta">
                <span>Daily {s.at}</span>
                {s.enabled && <span>Next: {nextRun(s.at)}</span>}
              </div>
              <div className="bt-meta" title={s.mail_to.join(", ")}>✉ {s.mail_to.join(", ")}</div>
              {s.last_run_at && (
                <div className="bt-meta">
                  <span style={{ color: bad ? "#ef4444" : ok ? "#16a34a" : "#d97706" }}>● {s.last_status}</span>
                  <span>{s.last_run_at.replace("T", " ").slice(0, 16)}</span>
                </div>
              )}
              <div style={{ display: "flex", gap: 12, marginTop: 6 }}>
                <button className="bt-link" disabled={running[s.id]} onClick={() => runNow(s)}>Run now</button>
                <button className="bt-link" onClick={() => toggle(s)}>{s.enabled ? "Pause" : "Resume"}</button>
                <button className="bt-link" style={{ color: "#ef4444" }} onClick={() => remove(s)}>Delete</button>
              </div>
            </div>
          );
        })}
      </section>
    </div>
  );
}

const CSS = `
.bt-head{display:flex;gap:12px;align-items:center;padding:12px 14px;border-radius:14px;border:1px solid var(--app-purple-border, var(--app-border));
  background:linear-gradient(135deg, rgba(var(--pa-rgb, 124,58,237),.16), rgba(0,0,0,.2) 75%)}
.bt-orb{width:38px;height:38px;border-radius:50%;flex-shrink:0;position:relative;
  background:radial-gradient(circle at 35% 30%, var(--pa-l, #a78bfa), var(--pa, #7c3aed) 60%, var(--pa-dd, #4c1d95));
  box-shadow:0 0 18px rgba(var(--pa-rgb, 124,58,237),.55)}
.bt-orb span{position:absolute;inset:-4px;border-radius:50%;border:2px solid rgba(var(--pa-rgb, 124,58,237),.45);animation:btPulse 2.4s ease-out infinite}
@keyframes btPulse{0%{transform:scale(.9);opacity:.9}100%{transform:scale(1.35);opacity:0}}
.bt-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:#22c55e;margin-right:4px;box-shadow:0 0 6px #22c55e;vertical-align:1px}
.bt-card{background:var(--app-card);border:1px solid var(--app-border);border-radius:14px;padding:12px 12px 14px}
.bt-label{font-size:10.5px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--app-text-muted)}
.bt-steps{display:flex;gap:4px;margin:10px 0 4px}
.bt-step{flex:1;display:flex;flex-direction:column;align-items:center;gap:3px;font-size:10.5px;color:var(--app-text-muted)}
.bt-step span{width:20px;height:20px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:10.5px;font-weight:700;
  border:1.5px solid rgba(255,255,255,.14);background:rgba(0,0,0,.4)}
.bt-step.now{color:var(--app-purple);font-weight:600}
.bt-step.now span{border-color:var(--app-purple);color:var(--app-purple);box-shadow:0 0 0 3px rgba(var(--pa-rgb, 124,58,237),.18)}
.bt-step.done span{background:var(--pa);border-color:var(--pa);color:#03140e}
.bt-input{flex:1;min-width:120px;height:34px;padding:0 10px;border:1.5px solid var(--app-border);border-radius:8px;font-size:13px;
  background:var(--app-input-bg, var(--app-card));color:var(--app-text)}
.bt-input:focus{outline:none;border-color:var(--app-purple)}
.bt-chips{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px 30px}
.bt-chip{padding:5px 11px;border-radius:99px;font-size:12.5px;font-weight:600;cursor:pointer;border:1px solid rgba(var(--pa-rgb),.45);
  background:rgba(var(--pa-rgb),.08);color:var(--app-purple);transition:transform .12s,background .12s}
.bt-chip:hover{background:rgba(var(--pa-rgb),.18)}
.bt-chip:hover,.bt-opt:hover{transform:translateY(-1px)}
.bt-opt{text-align:left;padding:8px 12px;border-radius:10px;cursor:pointer;border:1px solid rgba(var(--pa-rgb),.35);background:rgba(var(--pa-rgb),.07);
  color:var(--app-text);width:100%;transition:transform .12s,background .12s,border-color .12s}
.bt-opt:hover{background:rgba(var(--pa-rgb),.14);border-color:rgba(var(--pa-rgb),.6)}
.bt-opt.soon{border-style:dashed;opacity:.8}
.bt-plan{margin:0 0 0 30px;padding:4px 0}
.bt-err{font-size:12.5px;color:#ef4444;margin:4px 0 6px 30px}
.bt-link{background:none;border:none;padding:0;color:var(--app-purple);cursor:pointer;font-size:12.5px;font-weight:600}
.bt-link:disabled{opacity:.5;cursor:default}
.bt-muted{font-size:12.5px;color:var(--app-text-muted);margin:0 2px}
.bt-sched{background:var(--app-card);border:1px solid var(--app-border);border-left:3px solid var(--app-purple);border-radius:12px;padding:10px 12px;margin-bottom:8px}
.bt-sched.off{border-left-color:var(--app-border);opacity:.65}
.bt-meta{display:flex;gap:10px;flex-wrap:wrap;font-size:11.5px;color:var(--app-text-muted);margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bt-pill{font-size:10.5px;font-weight:700;padding:2px 8px;border-radius:99px;background:var(--app-hover, rgba(127,127,127,.15));color:var(--app-text-muted)}
.bt-pill.on{background:rgba(34,197,94,.15);color:#16a34a}
.bt-pill.run{background:rgba(var(--pa-rgb, 124,58,237),.18);color:var(--app-purple);animation:btBlink 1.2s ease-in-out infinite}
@keyframes btBlink{50%{opacity:.5}}
`;

function Bubble({ children }) {
  return (
    <div style={{ display: "flex", gap: 8, alignItems: "flex-start", margin: "10px 0 8px" }}>
      <div style={{ width: 22, height: 22, borderRadius: "50%", flexShrink: 0, marginTop: 2,
        background: "radial-gradient(circle at 35% 30%, var(--pa-l, #a78bfa), var(--pa, #7c3aed) 65%)" }} />
      <div style={{ fontSize: 13, lineHeight: 1.5, color: "var(--app-text)" }}>{children}</div>
    </div>
  );
}
function Mine({ children }) {
  return (
    <div style={{ display: "flex", justifyContent: "flex-end", margin: "4px 0" }}>
      <div style={{ padding: "5px 11px", borderRadius: 12, borderBottomRightRadius: 3, fontSize: 12.5, color: "#fff", maxWidth: "85%",
        background: "linear-gradient(135deg, var(--pa), var(--pa-dd))", wordBreak: "break-word" }}>{children}</div>
    </div>
  );
}
function Options({ children }) {
  return <div style={{ display: "flex", flexDirection: "column", gap: 6, margin: "0 0 8px 30px" }}>{children}</div>;
}
function Opt({ label, desc, onClick, soon }) {
  return (
    <button onClick={onClick} className={`bt-opt ${soon ? "soon" : ""}`}>
      <div style={{ fontSize: 13, fontWeight: 600, color: "var(--app-purple)" }}>{label}{soon && <span style={{ fontSize: 10, marginLeft: 6, opacity: .8 }}>SOON</span>}</div>
      {desc && <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", marginTop: 2 }}>{desc}</div>}
    </button>
  );
}
function Row({ children, style }) {
  return <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap", margin: "0 0 8px 30px", ...style }}>{children}</div>;
}
function Btn({ children, primary, ...p }) {
  return (
    <button {...p} style={{ height: 34, padding: "0 14px", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: p.disabled ? "not-allowed" : "pointer",
      opacity: p.disabled ? 0.6 : 1, border: primary ? "none" : "1px solid var(--app-border)",
      background: primary ? "linear-gradient(135deg, var(--pa), var(--pa-dd, #047857))" : "transparent", color: primary ? "#fff" : "var(--app-text)" }}>{children}</button>
  );
}
function PlanStep({ n, t, d, last }) {
  return (
    <div style={{ display: "flex", gap: 10 }}>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center" }}>
        <span style={{ width: 20, height: 20, borderRadius: "50%", fontSize: 10.5, fontWeight: 700, display: "flex", alignItems: "center",
          justifyContent: "center", background: "var(--app-purple-light)", color: "var(--app-purple)", border: "1.5px solid var(--app-purple)" }}>{n}</span>
        {!last && <span style={{ flex: 1, width: 2, minHeight: 12, background: "var(--app-purple-border, var(--app-border))" }} />}
      </div>
      <div style={{ paddingBottom: last ? 0 : 8, minWidth: 0 }}>
        <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--app-text)" }}>{t}</div>
        <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", wordBreak: "break-word" }}>{d}</div>
      </div>
    </div>
  );
}
