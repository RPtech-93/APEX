"use client";
import { useState, useEffect, useRef, forwardRef, memo } from "react";
import { useSession } from "next-auth/react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import PageWrapper from "@/components/PageWrapper";
import { useChatChannel } from "@/app/providers";
import { useVoiceRecorder } from "@/app/hooks/useVoiceRecorder";
import Planet from "@/components/Planet";
import { UserAvatar } from "@/components/Avatar";
import { AgentAvatar, Icon, agentAccent, agentInitials } from "@/lib/agentUi";

export const CHAT_PAGES = [
  {
    id: "general", label: "General", icon: "✦", href: "/dashboard",
    placeholder: "Ask me anything…",
    color: "var(--pa)", glow: "rgba(var(--pa-rgb),0.45)",
    suggestions: [
      { icon: "💡", text: "Explain this concept simply" },
      { icon: "📧", text: "Draft a professional email" },
      { icon: "🔢", text: "Help me with a calculation" },
      { icon: "🌐", text: "Translate this text" },
      { icon: "📋", text: "Create a checklist for me" },
      { icon: "🧠", text: "What do you think about this?" },
    ],
    emptyTitle: "What's on your mind?",
    emptyDesc: "Ask anything — ideas, questions, drafts, calculations.",
  },
  {
    id: "sap", label: "SAP Data", icon: "◎", href: "/dashboard/sap-chat",
    placeholder: "Ask about sales, branches, products, trends…",
    color: "var(--pa)", glow: "rgba(var(--pa-rgb),0.45)",
    suggestions: [
      { icon: "📈", text: "What are today's sales?" },
      { icon: "📅", text: "Show last 3 months sales" },
      { icon: "🏆", text: "Best performing branch this month?" },
      { icon: "📊", text: "Compare YTD vs last year" },
      { icon: "🛍️", text: "Top selling products?" },
      { icon: "🌍", text: "Region-wise sales breakdown" },
    ],
    emptyTitle: "Your SAP data, decoded",
    emptyDesc: "Live SAP HANA access — ask about revenue, branches, products.",
  },
  {
    id: "summarize", label: "Write", icon: "⌘", href: "/dashboard/write",
    placeholder: "Paste text to summarize, or describe what to write…",
    color: "var(--pa)", glow: "rgba(var(--pa-rgb),0.45)",
    suggestions: [
      { icon: "📝", text: "Summarize in 3 bullet points" },
      { icon: "📧", text: "Write a formal email" },
      { icon: "📄", text: "Rewrite more professionally" },
      { icon: "📋", text: "Create a meeting agenda" },
      { icon: "🗒️", text: "Make this shorter and clearer" },
      { icon: "🖊️", text: "Write an executive summary" },
    ],
    emptyTitle: "Let's write something",
    emptyDesc: "Paste text to summarize, or tell me what you need written.",
  },
  {
    id: "myfiles", label: "My Files", icon: "", href: "/dashboard/files-chat",
    placeholder: "Select a file from your hub, then ask anything…",
    color: "var(--pa)", glow: "rgba(var(--pa-rgb),0.45)",
    suggestions: [
      { icon: "📊", text: "Summarize this file" },
      { icon: "🔍", text: "What columns does it have?" },
      { icon: "📈", text: "What are the key trends?" },
      { icon: "🔢", text: "Show me the top 10 rows" },
      { icon: "❓", text: "Find any anomalies or outliers" },
      { icon: "📋", text: "Give me a data quality report" },
    ],
    emptyTitle: "Chat with your files",
    emptyDesc: "Select any file from your hub and ask questions — the AI reads it for you.",
  },
];

const MODEL_META = {
  "mistral:7b":       { label: "Apex Flash",  badge: "",   desc: "Fast, simple replies",                          note: "",   color: "#0d9488" },
  "qwen3-coder:30b":  { label: "Apex Pro",     badge: "",   desc: "Best for reports, Excel & structured output",  note: "",   color: "#f59e0b" },
  "nemotron-3.5-lightning:30b-a3b-q4_K_M": { label: "🐟 Nemo", badge: "NEW", desc: "NVIDIA Nemotron, fast agentic & tool use", note: "", color: "#76b900" },
  "qwen2.5:72b":      { label: "Qwen 2.5",     badge: "",   desc: "72B — deepest reasoning & SAP analysis",       note: "72B", color: "var(--pa)" },
};
const SPEED_ORDER = ["mistral:7b", "qwen3-coder:30b", "nemotron-3.5-lightning:30b-a3b-q4_K_M", "qwen2.5:72b"];

function copyToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  const el = document.createElement("textarea");
  el.value = text;
  el.style.position = "fixed";
  el.style.opacity = "0";
  document.body.appendChild(el);
  el.focus(); el.select();
  document.execCommand("copy");
  document.body.removeChild(el);
  return Promise.resolve();
}

function CopyButton({ text }) {
  const [copied, setCopied] = useState(false);
  return (
    <button onClick={() => { copyToClipboard(text).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); }).catch(() => {}); }}
      style={{ background: "none", border: "none", padding: "3px 8px", fontSize: 11, color: copied ? "#16a34a" : "#d1d5db", cursor: "pointer", fontWeight: 600, transition: "color 0.15s", borderRadius: 5 }}
      onMouseEnter={e => { if (!copied) e.currentTarget.style.color = "var(--pa)"; }}
      onMouseLeave={e => { if (!copied) e.currentTarget.style.color = "#d1d5db"; }}>
      {copied ? "✓ copied" : "⎘ copy"}
    </button>
  );
}

const AutoTextarea = forwardRef(function AutoTextarea({ value, onChange, placeholder, onSubmit, disabled }, ref) {
  const composingRef = useRef(false);
  useEffect(() => {
    if (!ref.current) return;
    ref.current.style.height = "auto";
    ref.current.style.height = Math.min(ref.current.scrollHeight, 160) + "px";
  }, [value, ref]);
  return (
    <textarea ref={ref} value={value} onChange={onChange} placeholder={placeholder} rows={1} disabled={disabled}
      onCompositionStart={() => { composingRef.current = true; }}
      onCompositionEnd={() => { composingRef.current = false; }}
      onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !composingRef.current) { e.preventDefault(); if (!disabled) onSubmit(); } }}
      className="apex-input"
      style={{ flex: 1, minHeight: 40, maxHeight: 160, padding: "10px 0 2px", border: "none", fontSize: 14, outline: "none", background: "transparent", resize: "none", overflowY: "auto", lineHeight: 1.65, fontFamily: "inherit", width: "100%" }}
    />
  );
});

// Memoised on the chip text: the parent re-renders on every keystroke and builds a new array each
// time, and remounting the chips then replayed their fade-in — the "blink" while typing.
const ContextualChips = memo(function ContextualChips({ chips, color, onSelect }) {
  if (!chips?.length) return null;
  return (
    <div style={{ display: "flex", gap: 7, padding: "8px 0", overflowX: "auto", scrollbarWidth: "none", alignItems: "center", flexShrink: 0 }}>
      <span style={{ fontSize: 10, color: "rgba(255,255,255,0.5)", fontWeight: 600, whiteSpace: "nowrap", letterSpacing: "0.06em", textTransform: "uppercase", flexShrink: 0 }}>Ask</span>
      {chips.map((text, i) => (
        <button key={text} onClick={() => onSelect(text)}
          style={{ padding: "5px 13px", background: "rgba(var(--pa-rgb),0.08)", border: "1px solid rgba(var(--pa-rgb),0.14)", borderRadius: 99, fontSize: 11.5, color: "var(--pa)", cursor: "pointer", fontWeight: 500, whiteSpace: "nowrap", flexShrink: 0, transition: "all 0.18s", animation: `fadeUp 0.3s ease ${i * 0.05}s both` }}
          onMouseEnter={e => { e.currentTarget.style.background = `color-mix(in srgb, ${color} 9%, transparent)`; e.currentTarget.style.borderColor = `color-mix(in srgb, ${color} 38%, transparent)`; }}
          onMouseLeave={e => { e.currentTarget.style.background = "rgba(var(--pa-rgb),0.08)"; e.currentTarget.style.borderColor = "rgba(var(--pa-rgb),0.14)"; }}>
          {text}
        </button>
      ))}
    </div>
  );
});

function formatValue(col, val) {
  if (val == null || val === "") return "—";
  const c = col.toUpperCase(); const n = parseFloat(val);
  if (c.endsWith("_CR") && !isNaN(n)) return `₹${n.toFixed(2)} Cr`;
  if ((c.includes("REVENUE") || c.includes("NETVALUE") || c.includes("VALUE") || c.includes("AMOUNT") || c.includes("SALES") || c.includes("BILLING")) && !isNaN(n)) {
    if (n >= 1e7) return `₹${(n / 1e7).toFixed(2)} Cr`;
    if (n >= 1e5) return `₹${(n / 1e5).toFixed(2)} L`;
    return `₹${n.toLocaleString("en-IN")}`;
  }
  if ((c.includes("QTY") || c.includes("QUANTITY") || c.includes("COUNT") || c.includes("UNITS")) && !isNaN(n)) return Number(n).toLocaleString("en-IN");
  if (!isNaN(n) && typeof val === "number") return Number.isInteger(n) ? n.toLocaleString("en-IN") : n.toFixed(2);
  return String(val);
}

function DataTable({ rows }) {
  if (!rows?.length) return null;
  const cols = Object.keys(rows[0]).filter(k => typeof rows[0][k] !== "object" || rows[0][k] === null);
  const isNum = c => { const u = c.toUpperCase(); return u.includes("VALUE") || u.includes("REVENUE") || u.includes("NETVALUE") || u.includes("QTY") || u.includes("COUNT") || u.includes("AMOUNT") || u.includes("SALES") || u.includes("QUANTITY"); };
  return (
    <div style={{ overflowX: "auto", marginTop: 12, borderRadius: 10, border: "1px solid rgba(var(--pa-rgb),0.2)" }}>
      <table style={{ borderCollapse: "collapse", width: "100%", fontSize: 12.5 }}>
        <thead>
          <tr>{cols.map(c => <th key={c} style={{ padding: "9px 14px", background: "linear-gradient(135deg,rgba(var(--pa-rgb),0.4),rgba(4,120,87,0.4))", color: "rgba(255,255,255,0.9)", fontWeight: 600, textAlign: isNum(c) ? "right" : "left", whiteSpace: "nowrap", fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.07em" }}>{c.replace(/_/g, " ")}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} style={{ background: i % 2 === 0 ? "rgba(255,255,255,0.04)" : "rgba(255,255,255,0.08)" }}>
              {cols.map(c => <td key={c} style={{ padding: "8px 14px", whiteSpace: "nowrap", fontWeight: isNum(c) ? 600 : 400, textAlign: isNum(c) ? "right" : "left", color: isNum(c) ? "#6d28d9" : "#374151", borderBottom: "1px solid rgba(var(--pa-rgb),0.06)", fontVariantNumeric: "tabular-nums" }}>{formatValue(c, row[c])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      <div style={{ padding: "5px 14px", fontSize: 10.5, color: "var(--pa)", background: "rgba(var(--pa-rgb),0.08)" }}>{rows.length} row{rows.length !== 1 ? "s" : ""}</div>
    </div>
  );
}

function AiMessage({ msg, isLast, onRegenerate }) {
  const { data: session } = useSession();
  const showRetry = (isLast || msg.isError) && !msg.streaming;
  const retryColor = msg.isError ? "#ef4444" : "#d1d5db";
  const retryHover = msg.isError ? "#dc2626" : "var(--pa)";
  async function downloadSavedFile() {
    const hdrs = {}; if (session?.user?.email) hdrs["X-User-Email"] = session.user.email;
    const r = await fetch(`/api/filehub/${msg.savedFile.id}/download`, { credentials: "include", headers: hdrs });
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = msg.savedFile.original_name; a.click();
    URL.revokeObjectURL(url);
  }
  return (
    <div className="chat-ai-outer" style={{ maxWidth: "86%", display: "flex", flexDirection: "column", gap: 6 }}>
      <div className="ai-msg" style={{ padding: "14px 18px", borderRadius: 18, borderBottomLeftRadius: 4, fontSize: 14, lineHeight: 1.75, background: msg.isError ? "rgba(239,68,68,0.1)" : "rgba(255,255,255,0.06)", color: "rgba(255,255,255,0.9)", maxWidth: "100%", overflowWrap: "break-word", wordBreak: "break-word", border: msg.isError ? "1px solid rgba(239,68,68,0.3)" : "1px solid rgba(var(--pa-rgb),0.1)", boxShadow: msg.isError ? "0 1px 6px rgba(239,68,68,0.08)" : "0 1px 6px rgba(var(--pa-rgb),0.06)" }}>
        {msg.streaming && !msg.text ? (
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div style={{ display: "flex", gap: 4 }}>
              {[0,1,2].map(i => <div key={i} style={{ width: 7, height: 7, borderRadius: "50%", background: "linear-gradient(135deg,var(--pa),var(--pa-d))", animation: `wave 1.4s ${i*0.2}s ease-in-out infinite` }} />)}
            </div>
            <span style={{ fontSize: 12, color: "#9ca3af", fontWeight: 500 }}>{msg.step || "Apex is thinking…"}</span>
          </div>
        ) : <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.text}</ReactMarkdown>}
        {msg.streaming && msg.text && msg.step && (
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8 }}>
            <div style={{ display: "flex", gap: 3 }}>
              {[0,1,2].map(i => <div key={i} style={{ width: 5, height: 5, borderRadius: "50%", background: "linear-gradient(135deg,var(--pa),var(--pa-d))", animation: `wave 1.4s ${i*0.2}s ease-in-out infinite` }} />)}
            </div>
            <span style={{ fontSize: 12, color: "#9ca3af", fontWeight: 500 }}>{msg.step}</span>
          </div>
        )}
        {msg.rows?.length > 0 && <DataTable rows={msg.rows} />}
        {msg.savedFile && (
          <div style={{ marginTop: 10, display: "inline-flex", alignItems: "center", gap: 6, background: "#f0fdf4", border: "1px solid #bbf7d0", borderRadius: 8, padding: "5px 10px" }}>
            <span style={{ fontSize: 13 }}>💾</span>
            <span style={{ fontSize: 12, color: "#15803d", fontWeight: 600 }}>Saved to My Files:</span>
            <span style={{ fontSize: 12, color: "#166534", fontWeight: 600 }}>{msg.savedFile.original_name}</span>
            <button onClick={downloadSavedFile} title="Download"
              style={{ background: "none", border: "none", padding: "2px 6px", fontSize: 13, color: "var(--pa)", cursor: "pointer", fontWeight: 700 }}>
              ↓ Download
            </button>
          </div>
        )}
      </div>
      <div style={{ display: "flex", gap: 2, alignItems: "center", paddingLeft: 4 }}>
        {msg.time && <span style={{ fontSize: 10, color: "#d1d5db", marginRight: 4 }}>{msg.time}</span>}
        <CopyButton text={msg.text} />
        {showRetry && (
          <button onClick={onRegenerate}
            style={{ background: "none", border: "none", padding: "3px 8px", fontSize: 11, color: retryColor, cursor: "pointer", transition: "color 0.15s", borderRadius: 5 }}
            onMouseEnter={e => e.currentTarget.style.color = retryHover}
            onMouseLeave={e => e.currentTarget.style.color = retryColor}>
            ↺ retry
          </button>
        )}
      </div>
    </div>
  );
}

function ModelPicker({ selectedModel, onChange, loadedModels, availableModels, modelsError }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const active = availableModels.find(m => m.id === selectedModel) || availableModels[0] || { label: "Model", badge: "✦", note: "", color: "#64748b" };
  const isLoaded = loadedModels.has(selectedModel);

  useEffect(() => {
    function h(e) { if (ref.current && !ref.current.contains(e.target)) setOpen(false); }
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);

  return (
    <div ref={ref} style={{ position: "relative" }}>
      <button onClick={() => setOpen(o => !o)}
        style={{ display: "flex", alignItems: "center", gap: 5, padding: "5px 10px", background: "rgba(255,255,255,0.08)", border: "1px solid rgba(255,255,255,0.15)", borderRadius: 8, fontSize: 11, fontWeight: 600, color: "#fff", cursor: "pointer", whiteSpace: "nowrap", transition: "all 0.15s" }}
        onMouseEnter={e => { e.currentTarget.style.background = "rgba(255,255,255,0.15)"; e.currentTarget.style.borderColor = "rgba(255,255,255,0.3)"; }}
        onMouseLeave={e => { e.currentTarget.style.background = "rgba(255,255,255,0.08)"; e.currentTarget.style.borderColor = "rgba(255,255,255,0.15)"; }}>
        <span style={{ color: active.color }}>{active.badge}</span>
        <span>{active.label}</span>
        {active.note && <span style={{ fontSize: 9, color: "rgba(255,255,255,0.5)", background: "rgba(255,255,255,0.1)", borderRadius: 4, padding: "1px 5px", fontWeight: 500 }}>{active.note}</span>}
        <span style={{ width: 5, height: 5, borderRadius: "50%", background: isLoaded ? "#16a34a" : "#d97706", flexShrink: 0 }} />
        <span style={{ fontSize: 8, color: "rgba(255,255,255,0.6)" }}>▾</span>
      </button>
      {open && (
        <div style={{ position: "absolute", bottom: "calc(100% + 8px)", right: 0, background: "rgba(10,15,20,0.95)", border: "1px solid rgba(255,255,255,0.12)", borderRadius: 14, boxShadow: "0 16px 48px rgba(var(--pa-rgb),0.12), 0 4px 16px rgba(0,0,0,0.08)", zIndex: 60, minWidth: "min(270px, calc(100vw - 24px))", maxWidth: "calc(100vw - 24px)", overflow: "hidden" }}>
          <div style={{ padding: "10px 14px 6px", fontSize: 9.5, fontWeight: 700, color: "rgba(255,255,255,0.4)", letterSpacing: "0.12em", textTransform: "uppercase" }}>Active Model</div>
          {availableModels.length === 0 && (
            <div style={{ padding: "6px 14px 14px", fontSize: 11.5, color: modelsError ? "#f87171" : "rgba(255,255,255,0.5)" }}>
              {modelsError || "Loading models…"}
            </div>
          )}
          {availableModels.map(m => {
            const loaded = loadedModels.has(m.id);
            return (
              <div key={m.id} onClick={() => { onChange(m.id); setOpen(false); }}
                style={{ display: "flex", alignItems: "center", gap: 12, padding: "10px 14px", cursor: "pointer", background: selectedModel === m.id ? "rgba(255,255,255,0.08)" : "transparent", borderLeft: selectedModel === m.id ? "2px solid var(--pa)" : "2px solid transparent", transition: "all 0.1s" }}
                onMouseEnter={e => { if (selectedModel !== m.id) e.currentTarget.style.background = "rgba(255,255,255,0.06)"; }}
                onMouseLeave={e => { if (selectedModel !== m.id) e.currentTarget.style.background = "transparent"; }}>
                <span style={{ fontSize: 22, color: m.color }}>{m.badge}</span>
                <div style={{ flex: 1 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span style={{ fontSize: 13, fontWeight: 700, color: "#fff" }}>{m.label}</span>
                    <span style={{ fontSize: 9, color: "rgba(255,255,255,0.5)", background: "rgba(255,255,255,0.1)", borderRadius: 4, padding: "1px 6px" }}>{m.note}</span>
                    <span style={{ fontSize: 9, fontWeight: 700, color: loaded ? "#16a34a" : "#d97706", background: loaded ? "#dcfce7" : "#fef3c7", borderRadius: 4, padding: "1px 6px" }}>{loaded ? "● ready" : "⏳ loading"}</span>
                  </div>
                  <p style={{ fontSize: 11, color: "rgba(255,255,255,0.45)", margin: "2px 0 0" }}>{m.desc}</p>
                  {!loaded && <p style={{ fontSize: 10, color: "#d97706", margin: "2px 0 0" }}>First response ~20–40s while loading</p>}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

// A team agent (from GET /api/agents) shown with the same layout as the built-in chat pages.
function agentPage(agent) {
  const color = agentAccent(agent.id);
  return {
    id: `agent:${agent.id}`, label: agent.name, icon: agentInitials(agent.name), href: `/dashboard/agents/${agent.id}`,
    placeholder: `Ask ${agent.name}…`,
    color, glow: `color-mix(in srgb, ${color} 45%, transparent)`,
    suggestions: (agent.starter_prompts || []).map(text => ({ icon: "💬", text })),
    emptyTitle: agent.name,
    emptyDesc: agent.description,
  };
}

// Team agents each have their own page (/dashboard/agents/<id>, `agent` prop) talking to the
// agent's own conversation ("agent:<id>"). They used to be a toggle on the General page; old
// ?agent=<id> links now lead to the agent's page.

export default function ChatShell({ useCaseId, agent = null }) {
  const { data: session } = useSession();
  const router = useRouter();
  const isGeneralPage = useCaseId === "general" && !agent;
  const activeAgent = agent;
  const channelId = useCaseId;
  const chat = useChatChannel(channelId);
  const { messages, input, loading, attachedFiles, hubFiles, selectedHubFile, savedFileToast } = chat;
  const [micToast, setMicToast] = useState(null);
  const [dragActive, setDragActive] = useState(false);
  const [loadedModels, setLoadedModels] = useState(new Set());
  const [availableModels, setAvailableModels] = useState([]);
  const [modelsError, setModelsError] = useState(null);
  const [selectedModel, setSelectedModel] = useState("qwen3-coder:30b");
  const bottomRef = useRef(null);
  const scrollContainerRef = useRef(null);
  const isAtBottomRef = useRef(true);
  const fileInputRef = useRef(null);
  const inputRef = useRef(null);

  // Only auto-follow new content (including streaming tokens) while the user
  // is already at/near the bottom — if they scroll up mid-response to read
  // something, stop yanking them back down until they scroll to the bottom again.
  // A plain onScroll check isn't enough here: tokens arrive many times a second,
  // each triggering a re-render, so a "smooth" scrollIntoView call restarts its
  // animation before it finishes — that animation itself fires scroll events
  // that look like "still at bottom" and fights any manual scroll the user makes
  // mid-stream. onWheel/onTouchMove catch the user's actual upward intent the
  // instant it happens, and the follow effect below jumps instantly (no
  // animation) instead of re-triggering an overlapping smooth scroll.
  function handleMessagesScroll() {
    const el = scrollContainerRef.current;
    if (!el) return;
    isAtBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }
  function handleMessagesWheel(e) {
    if (e.deltaY < 0) isAtBottomRef.current = false;
  }
  const touchYRef = useRef(null);
  function handleMessagesTouchStart(e) { touchYRef.current = e.touches[0]?.clientY ?? null; }
  function handleMessagesTouchMove(e) {
    const y = e.touches[0]?.clientY;
    if (touchYRef.current != null && y != null && y > touchYRef.current) isAtBottomRef.current = false;
    touchYRef.current = y;
  }

  useEffect(() => {
    if (!loading) inputRef.current?.focus();
  }, [loading]);

  const { recording: micRecording, transcribing: micTranscribing, toggle: toggleMic } = useVoiceRecorder(t => {
    if (t) { chat.setInput(t); setMicToast({ ok: true, text: t }); }
    else setMicToast({ ok: false, text: "Couldn't hear — try again." });
    setTimeout(() => setMicToast(null), 4000);
  });

  const userEmail = session?.user?.email || null;
  const displayName = session?.user?.name || userEmail?.split("@")[0] || "User";
  const activeUC = activeAgent ? agentPage(activeAgent) : (CHAT_PAGES.find(u => u.id === useCaseId) || CHAT_PAGES[0]);

  function refreshLoadedModels() {
    fetch("/api/assistant/models", { credentials: "include" })
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`Server responded ${r.status}`)))
      .then(data => {
        const models = data.models || [];
        const loaded = new Set(models.filter(m => m.loaded).map(m => m.id));
        const known = SPEED_ORDER.filter(id => models.some(m => m.id === id));
        const unknown = models.map(m => m.id).filter(id => !SPEED_ORDER.includes(id));
        const ordered = [...known, ...unknown].map(id => ({ id, ...(MODEL_META[id] || { label: id, badge: "✦", desc: "", note: "", color: "#64748b" }) }));
        setAvailableModels(ordered);
        setLoadedModels(loaded);
        setModelsError(ordered.length === 0 ? "No models available right now." : null);
        setSelectedModel(prev => {
          if (ordered.some(m => m.id === prev)) return prev;
          return ordered[0]?.id || "qwen3-coder:30b";
        });
      }).catch(() => setModelsError("Couldn't reach the model service — is the backend running?"));
  }

  useEffect(() => { refreshLoadedModels(); }, []);

  // Old agent links (/dashboard?agent=<id>) open the agent's own page.
  useEffect(() => {
    if (!isGeneralPage) return;
    const wanted = new URLSearchParams(window.location.search).get("agent");
    if (wanted) router.replace(`/dashboard/agents/${encodeURIComponent(wanted)}`);
  }, [isGeneralPage, router]);
  useEffect(() => {
    // empty chat: keep the welcome heading in view instead of jumping to the bottom
    if (!isAtBottomRef.current || messages.length === 0) return;
    const el = scrollContainerRef.current;
    if (el) el.scrollTop = el.scrollHeight; // instant — no animation to fight the user's next scroll
  }, [messages, loading]);
  useEffect(() => {
    if (useCaseId !== "myfiles") return;
    fetch("/api/filehub/list", { credentials: "include" })
      .then(r => r.json())
      .then(d => {
        const list = d.files || [];
        chat.setHubFiles(list);
        // ?file=<id> (Parquet Converter "Analyse in Chat") → that file is selected, ready for questions
        const want = new URLSearchParams(window.location.search).get("file");
        const f = want && list.find(x => x.id === want);
        if (f) {
          if (chat.selectedHubFile?.id !== f.id) chat.regenerateFrom([]);   // fresh chat for the new file
          chat.setSelectedHubFile(f);
          window.history.replaceState(null, "", window.location.pathname);
        }
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [useCaseId]);

  function send(e, override) {
    if (e?.preventDefault) e.preventDefault();
    const msg = override ?? input.trim();
    if (!msg && attachedFiles.length === 0) return;
    isAtBottomRef.current = true; // sending a message always follows the reply back to the bottom
    chat.sendMessage({ text: msg, useCase: channelId, model: selectedModel, attachedFiles, selectedHubFile }).finally(refreshLoadedModels);
  }

  function handleSuggestion(text) { chat.setInput(text); }

  function exportChat() {
    if (!messages.length) return;
    const h = `Apex Chat Export\nDate: ${new Date().toLocaleString()}\nUser: ${displayName}\n${"─".repeat(50)}`;
    const body = messages.map(m => {
      let b = m.text || "";
      if (m.rows?.length) { const c = Object.keys(m.rows[0]); b += "\n\n" + [c.join(" | "), c.map(() => "---").join(" | "), ...m.rows.map(r => c.map(k => r[k] ?? "").join(" | "))].join("\n"); }
      return `${m.role === "user" ? `You (${m.time||""})` : `Apex (${m.time||""})`}\n${b}`;
    }).join("\n\n" + "─".repeat(50) + "\n\n");
    const blob = new Blob([h + "\n\n" + body], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = `apex-chat-${new Date().toISOString().slice(0, 10)}.txt`;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function editMessage(msg) {
    chat.setInput(msg.text.replace(/\s*\[📎[^\]]*\]$/, ""));
    setTimeout(() => bottomRef.current?.scrollIntoView({ behavior: "smooth" }), 50);
  }

  function addFiles(fileList) {
    const incoming = Array.from(fileList || []);
    if (incoming.length) {
      chat.setAttachedFiles(prev => {
        const existing = new Set(prev.map(f => f.name));
        return [...prev, ...incoming.filter(f => !existing.has(f.name))];
      });
    }
  }

  function handleFileChange(e) {
    addFiles(e.target.files);
    e.target.value = "";
  }

  function handleFileDrop(e) {
    e.preventDefault();
    setDragActive(false);
    addFiles(e.dataTransfer.files);
  }

  const canSend = !loading && (!!input.trim() || attachedFiles.length > 0) && (useCaseId !== "myfiles" || !!selectedHubFile);

  const lastAi = [...messages].reverse().find(m => m.role === "ai");
  const contextChips = messages.length > 0 && !loading
    ? activeUC.suggestions.map(s => s.text)
    : [];

  return (
    <PageWrapper>
      <div className="chat-outer" style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0, background: "transparent", position: "relative" }}
        onDragOver={e => { e.preventDefault(); setDragActive(true); }}
        onDragLeave={e => { if (e.currentTarget.contains(e.relatedTarget)) return; setDragActive(false); }}
        onDrop={handleFileDrop}>
        {dragActive && (
          <div style={{ position: "absolute", inset: 0, zIndex: 100, background: "rgba(var(--pa-rgb),0.14)", border: "3px dashed var(--pa)", borderRadius: 16, display: "flex", alignItems: "center", justifyContent: "center", pointerEvents: "none", margin: 12 }}>
            <span style={{ fontSize: 18, fontWeight: 700, color: "#fff", background: "rgba(0,0,0,0.65)", padding: "10px 22px", borderRadius: 12 }}>📎 Drop files to attach</span>
          </div>
        )}
        <style>{`
          @keyframes wave{0%,60%,100%{transform:translateY(0);opacity:.5}30%{transform:translateY(-10px);opacity:1}}
          @keyframes fadeUp{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}
          @keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-10px)}}
          @keyframes micPulse{0%,100%{box-shadow:0 0 0 0 rgba(239,68,68,.4)}50%{box-shadow:0 0 0 8px rgba(239,68,68,0)}}
          .chat-outer{margin:-16px -16px -8px;width:calc(100% + 32px);max-width:none!important}@media(min-width:768px){.chat-outer{margin:-20px -28px -8px;width:calc(100% + 56px)}}
          .apex-msg{animation:fadeUp .28s cubic-bezier(.34,1.1,.64,1) both}
          .apex-input{caret-color:var(--pa)}
          .apex-input::placeholder{color:rgba(236,253,245,.42)}
          .ai-msg p{margin:0 0 8px}.ai-msg p:last-child{margin:0}
          .ai-msg strong{font-weight:700;color:var(--pa-pale)}
          .ai-msg a{color:var(--pa-xl);text-decoration:underline}
          .ai-msg code{background:rgba(var(--pa-rgb),.1);padding:2px 7px;border-radius:5px;font-size:12.5px;color:var(--pa-xxl);border:1px solid rgba(var(--pa-rgb),.2)}
          .ai-msg pre{background:rgba(0,0,0,.35);padding:14px 16px;border-radius:10px;overflow-x:auto;font-size:12.5px;color:var(--pa-pale);margin:6px 0;border:1px solid rgba(var(--pa-rgb),.15)}
          .ai-msg pre code{background:none;border:none;color:inherit;padding:0}
          .ai-msg ul,.ai-msg ol{padding-left:22px;margin:4px 0 8px}
          .ai-msg li{margin:3px 0;color:rgba(236,253,245,.88)}
          .ai-msg h1,.ai-msg h2,.ai-msg h3{font-weight:700;color:#f0fdf7;margin:10px 0 4px}
          .ai-msg table{border-collapse:collapse;font-size:12.5px;display:block;overflow-x:auto;max-width:100%;white-space:nowrap}
          .ai-msg th{background:rgba(var(--pa-rgb),.12);color:var(--pa-xxl);padding:6px 10px;text-align:left;white-space:nowrap}
          .ai-msg td{padding:6px 10px;border-bottom:1px solid rgba(var(--pa-rgb),.08);color:rgba(236,253,245,.85);white-space:nowrap}
          .composer-glow{background:linear-gradient(135deg,var(--pa),var(--pa-dd) 50%,var(--pa));padding:1.5px;border-radius:16px}
          .composer-glow:focus-within{filter:brightness(1.08)}
          .send-active:hover{transform:translateY(-1px);filter:brightness(1.08)}
          ::-webkit-scrollbar{width:3px;height:3px}
          ::-webkit-scrollbar-track{background:transparent}
          ::-webkit-scrollbar-thumb{background:rgba(var(--pa-rgb),.18);border-radius:99px}
          .suggestion-grid{display:grid;grid-template-columns:1fr;gap:8px;max-width:440px;margin:0 auto}
          @media(min-width:480px){.suggestion-grid{grid-template-columns:1fr 1fr}}
          @media(max-height:720px){.chat-empty{padding:16px 20px!important}.chat-empty-icon{display:none!important}.chat-empty-desc{margin-bottom:16px!important}}
          @media(max-width:640px){
            .chat-user-col{max-width:calc(100% - 44px)}
            .chat-ai-outer{max-width:calc(100% - 44px)!important}
          }
        `}</style>

        {/* ── Agent page: its own focused header instead of the chat tabs ── */}
        {activeAgent ? (
          <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "10px 20px", flexShrink: 0, minWidth: 0 }}>
            <Link href="/dashboard/agents" title="All agents" aria-label="All agents"
              style={{ display: "flex", alignItems: "center", justifyContent: "center", width: 30, height: 30, borderRadius: 8, color: "rgba(255,255,255,0.6)", textDecoration: "none", flexShrink: 0, border: "1px solid rgba(255,255,255,0.12)" }}>
              <Icon name="back" size={16} />
            </Link>
            <AgentAvatar agent={activeAgent} size={34} radius={10} />
            <div style={{ minWidth: 0, flex: 1 }}>
              <p style={{ margin: 0, fontSize: 14.5, fontWeight: 600, color: "#fff", lineHeight: 1.3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{activeAgent.name}</p>
              {activeAgent.description && (
                <p title={activeAgent.description} style={{ margin: 0, fontSize: 11.5, color: "rgba(255,255,255,0.5)", lineHeight: 1.4, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{activeAgent.description}</p>
              )}
            </div>
          </div>
        ) : (
        /* ── Chat page switcher (real navigation now, each keeps running independently) ── */
        <div style={{ display: "flex", gap: 8, padding: "10px 20px", flexShrink: 0, overflowX: "auto", scrollbarWidth: "none" }}>
          {CHAT_PAGES.filter(uc => uc.id !== "myfiles").map(uc => {
            const active = uc.id === useCaseId;
            return (
              <Link key={uc.id} href={uc.href}
                style={{ display: "flex", alignItems: "center", gap: 6, padding: "7px 18px", borderRadius: 999, fontSize: 13, fontWeight: 600, cursor: "pointer", textDecoration: "none", ...(active ? { background: `color-mix(in srgb, ${uc.color} 16%, transparent)`, color: uc.color, border: `1px solid color-mix(in srgb, ${uc.color} 55%, transparent)` } : { background: "rgba(255,255,255,0.05)", color: "rgba(255,255,255,0.75)", border: "1px solid rgba(255,255,255,0.14)" }), whiteSpace: "nowrap", flexShrink: 0, transition: "all 0.18s" }}>
                <span style={{ fontSize: 14 }}>{uc.icon}</span> {uc.label}
              </Link>
            );
          })}
          <Link href="/dashboard/projects"
            style={{ display: "flex", alignItems: "center", gap: 6, padding: "7px 18px", borderRadius: 999, fontSize: 13, fontWeight: 600, cursor: "pointer", textDecoration: "none", background: "rgba(255,255,255,0.05)", color: "rgba(255,255,255,0.75)", border: "1px solid rgba(255,255,255,0.14)", whiteSpace: "nowrap", flexShrink: 0, transition: "all 0.18s" }}>
            My Projects
          </Link>
        </div>
        )}

        {/* ── Messages ──────────────────────────────────────────────── */}
        {/* minHeight: 0 is load-bearing here — without it a flex child won't
            shrink below its content's height, so this list never scrolls on
            its own and the whole page (including the header tabs and input
            box) scrolls instead, which is also why it couldn't be scroll-
            locked from JS: the wheel/scroll events were firing on this div,
            but the *actual* scrolling was happening on an ancestor. */}
        <div ref={scrollContainerRef} onScroll={handleMessagesScroll} onWheel={handleMessagesWheel}
          onTouchStart={handleMessagesTouchStart} onTouchMove={handleMessagesTouchMove}
          style={{ flex: 1, minHeight: 0, overflowY: "auto", display: "flex", flexDirection: "column" }}>
          {messages.length === 0 ? (
            <div className="chat-empty" style={{ flex: 1, display: "flex", padding: "40px 20px" }}>
              <div style={{ textAlign: "center", maxWidth: 520, width: "100%", margin: "auto" }}>
                <div className="chat-empty-icon" style={{ position: "relative", display: "inline-flex", alignItems: "center", justifyContent: "center", width: 72, height: 72, borderRadius: "50%", background: `linear-gradient(145deg, color-mix(in srgb, ${activeUC.color} 16%, transparent), color-mix(in srgb, ${activeUC.color} 6%, transparent))`, border: `1.5px solid color-mix(in srgb, ${activeUC.color} 21%, transparent)`, marginBottom: 20, animation: "float 4.5s ease-in-out infinite", boxShadow: `0 0 36px color-mix(in srgb, ${activeUC.color} 16%, transparent)` }}>
                  <span style={{ fontSize: 32, filter: `drop-shadow(0 2px 8px ${activeUC.glow})` }}>{activeUC.icon}</span>
                </div>
                <h2 style={{ fontSize: 24, fontWeight: 800, letterSpacing: "-0.03em", color: "#fff", WebkitTextFillColor: "#fff", marginBottom: 8, lineHeight: 1.2 }}>
                  {activeUC.emptyTitle}
                </h2>
                <p className="chat-empty-desc" style={{ color: "rgba(255,255,255,0.7)", fontSize: 14, maxWidth: 360, margin: "0 auto 28px", lineHeight: 1.7 }}>{activeUC.emptyDesc}</p>
                <p style={{ fontSize: 10, color: "rgba(255,255,255,0.5)", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.12em", marginBottom: 12 }}>Try asking</p>
                <div className="suggestion-grid">
                  {activeUC.suggestions.slice(0, 6).map((s, i) => (
                    <button key={s.text} onClick={() => handleSuggestion(s.text)}
                      style={{ padding: "10px 14px", background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 12, fontSize: 12.5, color: "rgba(255,255,255,0.8)", cursor: "pointer", fontWeight: 500, transition: "all 0.18s", display: "flex", alignItems: "flex-start", gap: 8, textAlign: "left", boxShadow: "0 1px 3px rgba(0,0,0,0.04)", animation: `fadeUp 0.3s ease ${i * 0.05}s both` }}
                      onMouseEnter={e => { e.currentTarget.style.background = "rgba(255,255,255,0.1)"; e.currentTarget.style.borderColor = "rgba(255,255,255,0.2)"; e.currentTarget.style.color = "#fff"; e.currentTarget.style.boxShadow = "none"; }}
                      onMouseLeave={e => { e.currentTarget.style.background = "rgba(255,255,255,0.06)"; e.currentTarget.style.borderColor = "rgba(255,255,255,0.1)"; e.currentTarget.style.color = "rgba(255,255,255,0.8)"; e.currentTarget.style.boxShadow = "0 1px 3px rgba(0,0,0,0.04)"; }}>
                      <span style={{ fontSize: 16, flexShrink: 0, marginTop: 1 }}>{s.icon}</span>
                      <span style={{ lineHeight: 1.45 }}>{s.text}</span>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div style={{ maxWidth: 780, width: "100%", margin: "0 auto", padding: "24px 20px 8px", display: "flex", flexDirection: "column", gap: 0 }}>
              {messages.map((msg, i) => {
                const isLastAi = msg.role === "ai" && !messages.slice(i + 1).some(m => m.role === "ai");
                function retryAt() {
                  const prevUserIdx = messages.slice(0, i).map((m, j) => ({ m, j })).reverse().find(({ m }) => m.role === "user")?.j ?? -1;
                  if (prevUserIdx < 0) return;
                  const raw = messages[prevUserIdx].text.replace(/\s*\[📎[^\]]*\]$/, "");
                  chat.regenerateFrom(messages.slice(0, prevUserIdx));
                  send(null, raw);
                }
                function retryUserAt() {
                  const raw = msg.text.replace(/\s*\[📎[^\]]*\]$/, "");
                  chat.regenerateFrom(messages.slice(0, i));
                  send(null, raw);
                }
                return (
                  <div key={i} className="apex-msg" style={{ display: "flex", justifyContent: msg.role === "user" ? "flex-end" : "flex-start", marginBottom: 20, alignItems: "flex-start", gap: 10 }}>
                    {msg.role === "ai" && (
                      <Planet size={32} speed={16} glow={0.7} style={{ marginTop: 2 }} />
                    )}
                    {msg.role === "ai"
                      ? <AiMessage msg={msg} isLast={isLastAi} onRegenerate={retryAt} />
                      : (
                        <div className="chat-user-col" style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 4 }}>
                          <div style={{ maxWidth: "100%", padding: "11px 16px", borderRadius: 18, borderBottomRightRadius: 4, fontSize: 14, lineHeight: 1.65, background: "linear-gradient(135deg, var(--pa), var(--pa-dd))", color: "#fff", boxShadow: "0 3px 16px rgba(var(--pa-rgb),0.3)" }}>{(() => {
                          const fm = msg.text.match(/\s*\[\ud83d\udcce([^\]]*)\]$/);
                          const rawText = fm ? msg.text.slice(0, fm.index) : msg.text;
                          const fileNames = fm ? fm[1].split(",").map(s => s.trim()).filter(Boolean) : [];
                          return (
                            <>
                              {fileNames.length > 0 && (
                                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, justifyContent: "flex-end", marginBottom: rawText ? 6 : 0 }}>
                                  {fileNames.map((name, fi) => (
                                    <div key={fi} style={{ display: "flex", alignItems: "center", gap: 5, padding: "4px 10px", background: "rgba(255,255,255,0.16)", border: "1px solid rgba(255,255,255,0.28)", borderRadius: 10, fontSize: 12, color: "#fff", fontWeight: 600, maxWidth: 240 }}>
                                      <span style={{ flexShrink: 0 }}>📄</span>
                                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{name}</span>
                                    </div>
                                  ))}
                                </div>
                              )}
                              {rawText && <div>{rawText}</div>}
                            </>
                          );
                        })()}</div>
                          <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
                            {msg.time && <span style={{ fontSize: 10, color: "#d1d5db" }}>{msg.time}</span>}
                            <CopyButton text={msg.text} />
                            {!loading && (
                              <>
                                <button onClick={() => editMessage(msg)}
                                  style={{ background: "none", border: "none", padding: "2px 6px", fontSize: 11, color: "#d1d5db", cursor: "pointer", transition: "color 0.15s" }}
                                  onMouseEnter={e => e.currentTarget.style.color = "var(--pa)"}
                                  onMouseLeave={e => e.currentTarget.style.color = "#d1d5db"}>
                                  ✏ edit
                                </button>
                                <button onClick={retryUserAt}
                                  style={{ background: "none", border: "none", padding: "2px 6px", fontSize: 11, color: "#d1d5db", cursor: "pointer", transition: "color 0.15s" }}
                                  onMouseEnter={e => e.currentTarget.style.color = "var(--pa)"}
                                  onMouseLeave={e => e.currentTarget.style.color = "#d1d5db"}>
                                  ↺ retry
                                </button>
                              </>
                            )}
                          </div>
                        </div>
                      )}
                    {msg.role === "user" && (
                      <UserAvatar size={32} name={displayName} email={userEmail} style={{ marginTop: 2, boxShadow: "0 2px 10px rgba(var(--pa-rgb),0.35)" }} />
                    )}
                  </div>
                );
              })}

              {loading && !messages[messages.length - 1]?.streaming && (
                <div className="apex-msg" style={{ display: "flex", alignItems: "flex-start", gap: 10, marginBottom: 20 }}>
                  <Planet size={32} speed={6} glow={1} style={{ marginTop: 2 }} />
                  <div style={{ padding: "12px 16px", borderRadius: 18, borderBottomLeftRadius: 4, background: "rgba(255,255,255,0.06)", border: "1px solid rgba(var(--pa-rgb),0.1)", display: "flex", alignItems: "center", gap: 10 }}>
                    <div style={{ display: "flex", gap: 4 }}>
                      {[0, 1, 2].map(i => <div key={i} style={{ width: 7, height: 7, borderRadius: "50%", background: "linear-gradient(135deg,var(--pa),var(--pa-d))", animation: `wave 1.4s ${i * 0.2}s ease-in-out infinite` }} />)}
                    </div>
                    <span style={{ fontSize: 12, color: "#9ca3af", fontWeight: 500 }}>Apex is generating…</span>
                  </div>
                </div>
              )}

              {messages.length > 0 && !loading && (
                <div style={{ display: "flex", justifyContent: "center", gap: 8, marginBottom: 8 }}>
                  {[{ label: "↓ Export", fn: exportChat, hover: "var(--pa-xxl)" }, { label: "✕ Clear", fn: () => chat.clearChannel(), hover: "#ef4444" }].map(b => (
                    <button key={b.label} onClick={b.fn}
                      style={{ fontSize: 11, color: "#d1d5db", background: "none", border: "1px solid #e5e7eb", borderRadius: 99, cursor: "pointer", padding: "4px 14px", transition: "all 0.15s" }}
                      onMouseEnter={e => { e.currentTarget.style.color = b.hover; e.currentTarget.style.borderColor = b.hover; }}
                      onMouseLeave={e => { e.currentTarget.style.color = "#d1d5db"; e.currentTarget.style.borderColor = "#e5e7eb"; }}>
                      {b.label}
                    </button>
                  ))}
                </div>
              )}

              <div ref={bottomRef} />
            </div>
          )}
        </div>

        {/* ── Input Area ────────────────────────────────────────────── */}
        <div style={{ background: "transparent", borderTop: "1px solid rgba(var(--pa-rgb),0.08)", flexShrink: 0 }}>
          <div style={{ maxWidth: 780, margin: "0 auto", padding: "8px 20px 16px" }}>

            {contextChips.length > 0 && (
              <ContextualChips chips={contextChips} color={activeUC.color} onSelect={handleSuggestion} />
            )}

            <div className="composer-glow">
              <div style={{ background: "rgba(5,20,15,0.92)", borderRadius: 15 }}>

                {(micRecording || micTranscribing || micToast) && (
                  <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 14px 0" }}>
                    {micToast ? (
                      <>
                        <span style={{ fontSize: 12 }}>{micToast.ok ? "🎙️" : "⚠️"}</span>
                        <span style={{ fontSize: 12, color: micToast.ok ? "var(--pa-l)" : "#f87171", fontWeight: 600 }}>
                          {micToast.ok ? `Heard: "${micToast.text}"` : micToast.text}
                        </span>
                        {micToast.ok && <span style={{ fontSize: 11, color: "#9ca3af" }}>· Enter to send</span>}
                      </>
                    ) : (
                      <>
                        <div style={{ width: 6, height: 6, borderRadius: "50%", background: micTranscribing ? "var(--pa)" : "#ef4444", animation: "micPulse 1.2s ease-in-out infinite" }} />
                        <span style={{ fontSize: 12, color: micTranscribing ? "#a78bfa" : "#ef4444", fontWeight: 600 }}>
                          {micTranscribing ? "Transcribing…" : "Recording… speak now"}
                        </span>
                      </>
                    )}
                  </div>
                )}

                {savedFileToast && (
                  <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 14px 0" }}>
                    <span style={{ fontSize: 13 }}>💾</span>
                    <span style={{ fontSize: 12, color: "#16a34a", fontWeight: 600 }}>Saved to My Files:</span>
                    <span style={{ fontSize: 12, color: "var(--pa-l)", fontWeight: 700 }}>{savedFileToast.name}</span>
                    <a href="/dashboard/my-files" style={{ fontSize: 11, color: "var(--pa)", textDecoration: "underline", marginLeft: 4 }}>View</a>
                  </div>
                )}

                {useCaseId === "myfiles" && (
                  <div style={{ padding: "8px 14px 0", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span style={{ fontSize: 11, color: "rgba(236,253,245,0.5)", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", flexShrink: 0 }}>File</span>
                    {hubFiles.length === 0 ? (
                      <span style={{ fontSize: 12, color: "#9ca3af" }}>
                        No files in your hub —{" "}
                        <a href="/dashboard/my-files" style={{ color: "var(--pa)", textDecoration: "underline" }}>upload one</a>
                      </span>
                    ) : (
                      <select
                        value={selectedHubFile?.id || ""}
                        onChange={e => {
                          const f = hubFiles.find(f => f.id === e.target.value) || null;
                          chat.setSelectedHubFile(f);
                        }}
                        style={{ flex: 1, padding: "5px 10px", borderRadius: 8, border: "1px solid rgba(var(--pa-rgb),0.3)", fontSize: 12.5, background: "var(--app-card, #fff)", color: "#374151", outline: "none", cursor: "pointer", maxWidth: 420 }}>
                        <option value="">— select a file —</option>
                        {hubFiles.map(f => (
                          <option key={f.id} value={f.id}>
                            {f.original_name}{f.rows ? ` (${Number(f.rows).toLocaleString()} rows)` : ""}
                          </option>
                        ))}
                      </select>
                    )}
                    {selectedHubFile && (
                      <span style={{ fontSize: 11, color: "var(--pa)", background: "rgba(var(--pa-rgb),0.08)", border: "1px solid rgba(var(--pa-rgb),0.2)", borderRadius: 6, padding: "2px 8px", fontWeight: 600 }}>
                        {selectedHubFile.type === "tabular" ? `📊 ${selectedHubFile.rows?.toLocaleString()} × ${selectedHubFile.cols}` : "📄 Document"}
                      </span>
                    )}
                  </div>
                )}

                {attachedFiles.length > 0 && (
                  <div style={{ padding: "8px 14px 0", display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {attachedFiles.map((file, i) => (
                      <div key={i} style={{ display: "flex", alignItems: "center", gap: 5, padding: "3px 8px 3px 8px", background: "rgba(var(--pa-rgb),0.12)", border: "1px solid rgba(var(--pa-rgb),0.22)", borderRadius: 99, fontSize: 12, color: "#a78bfa", fontWeight: 600, maxWidth: 220 }}>
                        <span style={{ flexShrink: 0 }}>📎</span>
                        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{file.name}</span>
                        <span style={{ fontSize: 10, color: "rgba(var(--pa-xl-rgb),0.6)", flexShrink: 0 }}>({(file.size / 1024).toFixed(0)} KB)</span>
                        <button onClick={() => chat.setAttachedFiles(prev => prev.filter((_, j) => j !== i))} style={{ background: "none", border: "none", cursor: "pointer", color: "#a78bfa", fontSize: 14, padding: "0 2px", lineHeight: 1, flexShrink: 0 }}>×</button>
                      </div>
                    ))}
                    {attachedFiles.length > 1 && (
                      <button onClick={() => chat.setAttachedFiles([])} style={{ fontSize: 11, color: "rgba(var(--pa-xl-rgb),0.8)", background: "none", border: "1px solid rgba(var(--pa-rgb),0.22)", borderRadius: 99, padding: "3px 10px", cursor: "pointer", fontWeight: 600 }}>
                        Clear all
                      </button>
                    )}
                  </div>
                )}

                {!loadedModels.has(selectedModel) && loadedModels.size > 0 && (
                  <div style={{ display: "flex", alignItems: "center", gap: 7, padding: "7px 14px 0" }}>
                    <span style={{ fontSize: 11 }}>⏳</span>
                    <span style={{ fontSize: 11, color: "#d97706", fontWeight: 600 }}>Model loading — first response may take 20–40s</span>
                  </div>
                )}

                <div style={{ padding: "10px 14px 2px" }}>
                  <AutoTextarea ref={inputRef} value={input} onChange={e => chat.setInput(e.target.value)}
                    placeholder={micRecording ? "Speak now…" : micTranscribing ? "Transcribing your voice…" : activeUC.placeholder}
                    onSubmit={() => send(null)} disabled={loading} />
                </div>

                <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", rowGap: 6, padding: "4px 10px 10px" }}>
                  <div style={{ display: "flex", gap: 2, flexShrink: 0 }}>
                    <input ref={fileInputRef} type="file" multiple accept=".pdf,.docx,.doc,.txt,.csv,.md,.log,.xlsx,.xls,.pptx,.ppt,.zip" style={{ display: "none" }} onChange={handleFileChange} />
                    <button type="button" onClick={() => fileInputRef.current?.click()} title="Attach files"
                      style={{ width: 38, height: 38, background: attachedFiles.length > 0 ? "rgba(var(--pa-rgb),0.1)" : "transparent", border: "none", borderRadius: 8, cursor: "pointer", display: "flex", alignItems: "center", justifyContent: "center", transition: "background 0.15s", flexShrink: 0 }}
                      onMouseEnter={e => { if (!attachedFiles.length) e.currentTarget.style.background = "rgba(var(--pa-rgb),0.14)"; }}
                      onMouseLeave={e => { if (!attachedFiles.length) e.currentTarget.style.background = "transparent"; }}>
                      <span style={{ fontSize: 16, opacity: attachedFiles.length > 0 ? 1 : 0.5 }}>📎</span>
                    </button>
                    <button type="button" onClick={toggleMic} disabled={micTranscribing} title={micRecording ? "Stop" : "Voice"}
                      style={{ width: 38, height: 38, background: micRecording ? "rgba(var(--pa-rgb),0.1)" : "transparent", border: "none", borderRadius: 8, cursor: micTranscribing ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", transition: "background 0.15s", animation: micRecording ? "micPulse 1.2s ease-in-out infinite" : "none", flexShrink: 0 }}
                      onMouseEnter={e => { if (!micRecording) e.currentTarget.style.background = "rgba(var(--pa-rgb),0.14)"; }}
                      onMouseLeave={e => { if (!micRecording) e.currentTarget.style.background = "transparent"; }}>
                      {micTranscribing ? (
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="var(--pa)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ animation: "wave 1.2s ease-in-out infinite" }}><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                      ) : (
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={micRecording ? "#ef4444" : "rgba(236,253,245,0.6)"} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/></svg>
                      )}
                    </button>
                  </div>

                  <div style={{ display: "flex", gap: 8, alignItems: "center", flexShrink: 0, marginLeft: "auto" }}>
                    {!activeAgent && <ModelPicker selectedModel={selectedModel} onChange={setSelectedModel} loadedModels={loadedModels} availableModels={availableModels} modelsError={modelsError} />}
                    {loading ? (
                      <button type="button" onClick={() => chat.stopGeneration()}
                        style={{ height: 36, padding: "0 16px", background: "rgba(239,68,68,0.08)", color: "#f87171", border: "1px solid rgba(239,68,68,0.18)", borderRadius: 10, fontSize: 12, fontWeight: 700, cursor: "pointer", transition: "all 0.15s" }}
                        onMouseEnter={e => { e.currentTarget.style.background = "#ef4444"; e.currentTarget.style.color = "#fff"; }}
                        onMouseLeave={e => { e.currentTarget.style.background = "rgba(239,68,68,0.08)"; e.currentTarget.style.color = "#f87171"; }}>
                        ⬛ Stop
                      </button>
                    ) : (
                      <button type="button" onClick={() => send(null)} disabled={!canSend}
                        className={canSend ? "send-active" : ""}
                        style={{ height: 36, padding: "0 20px", background: canSend ? "linear-gradient(135deg, var(--pa), var(--pa-dd))" : "rgba(255,255,255,0.1)", color: canSend ? "#fff" : "rgba(255,255,255,0.3)", border: "none", borderRadius: 10, fontSize: 13, fontWeight: 700, cursor: canSend ? "pointer" : "not-allowed", boxShadow: canSend ? "0 0 18px rgba(var(--pa-rgb),0.28)" : "none", transition: "all 0.18s" }}>
                        Send ↑
                      </button>
                    )}
                  </div>
                </div>

              </div>
            </div>
          </div>
        </div>

      </div>
    </PageWrapper>
  );
}
