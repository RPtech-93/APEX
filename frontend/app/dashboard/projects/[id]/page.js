"use client";
import { useState, useEffect, useRef, useCallback } from "react";
import { useParams, useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useProjectChat } from "@/app/providers";
import { useVoiceRecorder } from "@/app/hooks/useVoiceRecorder";

const MODEL_META = {
  "mistral:7b":      { label: "Apex Flash", badge: "",   desc: "Fast, simple replies",                          note: "",   color: "#0d9488" },
  "qwen3-coder:30b": { label: "Apex Pro",    badge: "",   desc: "Best for reports, Excel & structured output",  note: "",   color: "#f59e0b" },
  "nemotron-3.5-lightning:30b-a3b-q4_K_M": { label: "🐟 Nemo", badge: "NEW", desc: "NVIDIA Nemotron, fast agentic & tool use", note: "", color: "#76b900" },
  "qwen2.5:72b":     { label: "Qwen 2.5",    badge: "",   desc: "72B — deepest reasoning & SAP analysis",       note: "72B", color: "#10b981" },
};
const SPEED_ORDER = ["mistral:7b", "qwen3-coder:30b", "nemotron-3.5-lightning:30b-a3b-q4_K_M", "qwen2.5:72b"];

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
        <div style={{ position: "absolute", bottom: "calc(100% + 8px)", left: 0, background: "rgba(10,15,20,0.95)", border: "1px solid rgba(255,255,255,0.12)", borderRadius: 14, boxShadow: "0 16px 48px rgba(139,92,246,0.12), 0 4px 16px rgba(0,0,0,0.08)", zIndex: 60, minWidth: "min(270px, calc(100vw - 24px))", maxWidth: "calc(100vw - 24px)", overflow: "hidden" }}>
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
                style={{ display: "flex", alignItems: "center", gap: 12, padding: "10px 14px", cursor: "pointer", background: selectedModel === m.id ? "rgba(255,255,255,0.08)" : "transparent", borderLeft: selectedModel === m.id ? "2px solid #10b981" : "2px solid transparent", transition: "all 0.1s" }}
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

function copyToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  const el = document.createElement("textarea");
  el.value = text; el.style.position = "fixed"; el.style.opacity = "0";
  document.body.appendChild(el); el.focus(); el.select();
  document.execCommand("copy"); document.body.removeChild(el);
  return Promise.resolve();
}

function CopyBtn({ text, color }) {
  const [copied, setCopied] = useState(false);
  return (
    <button onClick={() => copyToClipboard(text).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); }).catch(() => {})}
      title="Copy message"
      style={{ background: "none", border: `1px solid ${copied ? "#bbf7d0" : "var(--app-border)"}`, borderRadius: 5, padding: "2px 8px", fontSize: 10.5, color: copied ? "#16a34a" : "var(--app-text-muted)", cursor: "pointer", fontWeight: 600, transition: "all 0.15s", whiteSpace: "nowrap" }}>
      {copied ? "✓ copied" : "⎘ copy"}
    </button>
  );
}

const ACCEPT = ".pdf,.docx,.doc,.txt,.md,.log,.csv,.tsv,.xlsx,.xls,.json,.parquet,.pptx,.ppt";

function fmtSize(b) {
  if (!b) return "0 B";
  const k = 1024, u = ["B","KB","MB","GB"], i = Math.floor(Math.log(b)/Math.log(k));
  return parseFloat((b/Math.pow(k,i)).toFixed(1)) + " " + u[i];
}

function Spinner({ size = 18, color = "var(--app-purple)" }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      style={{ animation: "p-spin 0.8s linear infinite", display: "block" }}>
      <circle cx="12" cy="12" r="10" stroke={color} strokeWidth="2.5" strokeOpacity="0.2" />
      <path d="M12 2a10 10 0 0 1 10 10" stroke={color} strokeWidth="2.5" strokeLinecap="round" />
    </svg>
  );
}

export default function ProjectPage() {
  const { id }      = useParams();
  const router      = useRouter();
  const { data: session, status: sessionStatus } = useSession();
  const msgEnd      = useRef(null);
  const scrollContainerRef = useRef(null);
  const isAtBottomRef = useRef(true);
  const touchYRef   = useRef(null);
  const fileInput   = useRef(null);
  const textareaRef = useRef(null);
  const composingRef = useRef(false);

  const pc = useProjectChat(id);
  const { input, loading: chatLoading } = pc;
  const messages = pc.messages || [];
  const savedFileSeenRef = useRef(null);

  const [project,  setProject]  = useState(null);
  const [files,    setFiles]    = useState([]);
  const [loading,  setLoading]  = useState(true);
  const [error,    setError]    = useState("");

  const [selectedModel,  setSelectedModel]  = useState("mistral:7b");
  const [loadedModels,   setLoadedModels]   = useState(new Set());
  const [availableModels,setAvailableModels] = useState([]);
  const [modelsError,    setModelsError]    = useState(null);

  const [showFiles,   setShowFiles]   = useState(true);   // right panel toggle
  const [menuOpen,    setMenuOpen]    = useState(false);   // mobile header actions menu
  const menuRef = useRef(null);
  useEffect(() => {
    function h(e) { if (menuRef.current && !menuRef.current.contains(e.target)) setMenuOpen(false); }
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);
  // On mobile the files panel is a full-screen overlay (see .p-files-panel),
  // so defaulting it open there hides the whole chat/header behind it the
  // moment a project loads. Default it closed on narrow screens only --
  // desktop keeps the old "open by default" inline-sidebar behavior.
  useEffect(() => {
    if (typeof window !== "undefined" && window.innerWidth <= 1024) setShowFiles(false);
  }, []);
  const [uploading,   setUploading]   = useState(false);
  const [uploadPct,   setUploadPct]   = useState(null);
  const [uploadName,  setUploadName]  = useState("");
  const [dragover,    setDragover]    = useState(false);
  const [deletingFid, setDeletingFid] = useState(null);
  const [fileError,   setFileError]   = useState("");
  const [savedToast,  setSavedToast]  = useState(null);
  const [clearing,    setClearing]    = useState(false);
  const [micToast,    setMicToast]    = useState(null);

  const { recording: micRecording, transcribing: micTranscribing, toggle: toggleMic } = useVoiceRecorder(t => {
    if (t) { pc.setInput(t); setMicToast({ ok: true, text: t }); }
    else setMicToast({ ok: false, text: "Couldn't hear — try again." });
    setTimeout(() => setMicToast(null), 4000);
  });

  const emailHdr = useCallback(() => {
    const email = session?.user?.email;
    return email ? { "X-User-Email": email } : {};
  }, [session]);

  function refreshLoadedModels() {
    fetch("/api/assistant/models", { credentials: "include" })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(data => {
        const models = data.models || [];
        const loaded = new Set(models.filter(m => m.loaded).map(m => m.id));
        const known = SPEED_ORDER.filter(id => models.some(m => m.id === id));
        const unknown = models.map(m => m.id).filter(id => !SPEED_ORDER.includes(id));
        const ordered = [...known, ...unknown].map(id => ({ id, ...(MODEL_META[id] || { label: id, badge: "✦", desc: "", note: "", color: "#64748b" }) }));
        setAvailableModels(ordered);
        setLoadedModels(loaded);
        setModelsError(ordered.length === 0 ? "No models available right now." : null);
        setSelectedModel(prev => ordered.some(m => m.id === prev) ? prev : "mistral:7b");
      }).catch(() => setModelsError("Couldn't reach the model service."));
  }
  useEffect(() => { refreshLoadedModels(); }, []);

  // ── load project ────────────────────────────────────────────────────────────
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const res  = await fetch(`/api/projects/${id}`, { credentials: "include", headers: emailHdr() });
      const data = await res.json();
      if (data.error) { setError(data.error); return; }
      setProject(data.project);
      setFiles(data.files || []);
      // Only seed from server history the first time this project is opened this
      // session — if we've already got a live conversation (incl. mid-stream),
      // keep it instead of clobbering it with a re-fetch.
      if (pc.messages === null) {
        pc.setMessages((data.history || []).map(h => ({
          role:      h.role,
          text:      h.text,
          time:      h.time ? new Date(h.time).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "",
          savedFile: h.saved_file || null,
        })));
      }
    } catch { setError("Could not load project"); }
    finally   { setLoading(false); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, emailHdr]);

  useEffect(() => { if (sessionStatus !== "loading") load(); }, [load, sessionStatus]);
  // Only auto-follow new/streaming content while the user is already at/near the
  // bottom — a "smooth" scrollIntoView on every token update re-triggers its
  // animation faster than the user can scroll away, fighting any manual scroll.
  // Jumping instantly (no animation) and gating on isAtBottomRef fixes that.
  useEffect(() => {
    if (!isAtBottomRef.current) return;
    const el = scrollContainerRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, chatLoading]);
  function handleMessagesScroll() {
    const el = scrollContainerRef.current;
    if (!el) return;
    isAtBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }
  function handleMessagesWheel(e) {
    if (e.deltaY < 0) isAtBottomRef.current = false;
  }
  function handleMessagesTouchStart(e) { touchYRef.current = e.touches[0]?.clientY ?? null; }
  function handleMessagesTouchMove(e) {
    const y = e.touches[0]?.clientY;
    if (touchYRef.current != null && y != null && y > touchYRef.current) isAtBottomRef.current = false;
    touchYRef.current = y;
  }
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 160) + "px";
  }, [input]);
  useEffect(() => {
    if (!chatLoading) textareaRef.current?.focus();
  }, [chatLoading]);

  // ── upload ──────────────────────────────────────────────────────────────────
  async function uploadFile(file) {
    setUploading(true); setFileError(""); setUploadPct(0); setUploadName(file.name);
    const fd = new FormData(); fd.append("file", file);
    try {
      const xhr = new XMLHttpRequest();
      const result = await new Promise((resolve, reject) => {
        xhr.upload.onprogress = e => { if (e.lengthComputable) setUploadPct(Math.round(e.loaded / e.total * 100)); };
        xhr.onload = () => {
          try { const d = JSON.parse(xhr.responseText); d.ok ? resolve(d) : reject(new Error(d.error || "Failed")); }
          catch { reject(new Error("Bad response")); }
        };
        xhr.onerror = () => reject(new Error("Network error"));
        xhr.open("POST", `/api/projects/${id}/upload`);
        const email = session?.user?.email;
        if (email) xhr.setRequestHeader("X-User-Email", email);
        xhr.send(fd);
      });
      setFiles(prev => [result.file, ...prev]);
      setShowFiles(true);
    } catch (e) { setFileError(e.message); }
    finally { setUploading(false); setUploadPct(null); setUploadName(""); }
  }

  function handleDrop(e) {
    e.preventDefault(); setDragover(false);
    Array.from(e.dataTransfer.files || []).forEach(uploadFile);
  }

  async function deleteFile(fid) {
    setDeletingFid(fid);
    try {
      await fetch(`/api/projects/${id}/files/${fid}`, { method: "DELETE", credentials: "include", headers: emailHdr() });
      setFiles(prev => prev.filter(f => f.id !== fid));
    } catch { setFileError("Delete failed"); }
    finally { setDeletingFid(null); }
  }

  async function downloadSavedFile(f) {
    const r = await fetch(`/api/projects/${id}/files/${f.id}/download`, { credentials: "include", headers: emailHdr() });
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = f.original_name; a.click();
    URL.revokeObjectURL(url);
  }

  async function clearHistory() {
    if (!confirm("Clear this conversation? Files are kept.")) return;
    setClearing(true);
    try {
      await fetch(`/api/projects/${id}/history`, { method: "DELETE", credentials: "include", headers: emailHdr() });
      pc.setMessages([]);
    } catch { }
    finally { setClearing(false); }
  }

  // ── chat ────────────────────────────────────────────────────────────────────
  // The actual fetch + SSE-stream loop lives in ProjectChatProvider (app/providers.js)
  // so it keeps running even if this page unmounts — navigating away and back (or
  // switching projects) never cancels a response mid-generation.
  function send(e) {
    if (e?.preventDefault) e.preventDefault();
    if (!input.trim() || chatLoading) return;
    isAtBottomRef.current = true; // sending a message always follows the reply back to the bottom
    pc.sendMessage({ text: input, model: selectedModel });
    refreshLoadedModels();
  }

  function editMessage(msg) {
    pc.setInput(msg.text);
    setTimeout(() => textareaRef.current?.focus(), 50);
  }

  function retryUserAt(i) {
    const raw = messages[i].text;
    isAtBottomRef.current = true;
    pc.setMessages(messages.slice(0, i));
    pc.sendMessage({ text: raw, model: selectedModel });
  }

  function retryAiAt(i) {
    const prevUserIdx = messages.slice(0, i).map((m, j) => ({ m, j })).reverse().find(({ m }) => m.role === "user")?.j ?? -1;
    if (prevUserIdx < 0) return;
    const raw = messages[prevUserIdx].text;
    isAtBottomRef.current = true;
    pc.setMessages(messages.slice(0, prevUserIdx));
    pc.sendMessage({ text: raw, model: selectedModel });
  }

  // Whenever the persisted conversation gets a new savedFile (a document the AI
  // generated), reflect it in the file list + toast exactly once.
  useEffect(() => {
    const last = messages[messages.length - 1];
    if (last?.savedFile && last.savedFile.id !== savedFileSeenRef.current) {
      savedFileSeenRef.current = last.savedFile.id;
      setFiles(prev => prev.some(f => f.id === last.savedFile.id) ? prev : [last.savedFile, ...prev]);
      setSavedToast(last.savedFile.original_name);
      setTimeout(() => setSavedToast(null), 4000);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages]);

  // ── loading / error states ───────────────────────────────────────────────
  if (loading) return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "70vh", gap: 12, color: "var(--app-text-muted)" }}>
      <Spinner size={22} /> <span style={{ fontSize: 14 }}>Loading project…</span>
    </div>
  );
  if (error) return (
    <div style={{ textAlign: "center", padding: "4rem", color: "#dc2626" }}>
      <div style={{ fontSize: 36, marginBottom: 12 }}>⚠️</div>
      <p style={{ fontSize: 15, fontWeight: 600 }}>{error}</p>
      <button onClick={() => router.push("/dashboard/my-files")}
        style={{ marginTop: 16, padding: "8px 20px", borderRadius: 9, border: "1px solid var(--app-border)", background: "none", color: "var(--app-text)", cursor: "pointer", fontSize: 13 }}>
        ← My Files
      </button>
    </div>
  );

  const color    = project?.color || "#10b981";
  const canSend  = !!input.trim() && !chatLoading;

  return (
    <>
      <style>{`
        @keyframes p-spin   { to { transform: rotate(360deg); } }
        .proj-md{max-width:100%;overflow-x:auto}
        .proj-md table{border-collapse:collapse;font-size:12.5px;display:block;overflow-x:auto;max-width:100%;white-space:nowrap;margin:8px 0}
        .proj-md th{background:var(--app-border);color:var(--app-text);font-weight:700;padding:6px 10px;text-align:left;border:1px solid var(--app-border)}
        .proj-md td{padding:5px 10px;border:1px solid var(--app-border);color:var(--app-text)}
        .proj-md pre{max-width:100%;overflow-x:auto;background:rgba(0,0,0,0.05);padding:8px 10px;border-radius:8px;font-size:12px}
        .proj-md p{margin:0 0 8px}
        @keyframes p-up     { from { opacity:0; transform:translateY(6px); } to { opacity:1; transform:translateY(0); } }
        @keyframes p-bounce { 0%,80%,100%{transform:translateY(0)} 40%{transform:translateY(-8px)} }
        @keyframes p-cursor { 0%,100%{opacity:1} 50%{opacity:0} }
        @keyframes micPulse { 0%,100%{opacity:1} 50%{opacity:0.4} }
        .p-cursor::after { content:"▋"; font-size:0.85em; animation:p-cursor 0.9s step-start infinite; color:var(--app-purple); margin-left:1px; }
        .p-file-row:hover { background: var(--app-hover) !important; }
        .p-del-btn:hover  { color:#dc2626 !important; background:#fef2f2 !important; border-color:#fecaca !important; }
        .p-chip:hover     { opacity: 0.8; }
        .p-files-close    { display: none; }
        .p-actions-kebab  { display: none; }
        @media (max-width: 768px) {
          /* On mobile the 270px inline sidebar would squash the chat column
             down to almost nothing -- use the same backdrop+card modal
             pattern already proven in my-files/page.js's Create Project
             modal, instead of stretching the sidebar itself full-screen. */
          .p-files-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.45);
            z-index: 1000; display: flex; align-items: center; justify-content: center; padding: 16px; }
          .p-files-panel { width: 100% !important; max-width: 420px; max-height: 82vh;
            border-radius: 16px !important; border-left: none !important;
            box-shadow: 0 20px 60px rgba(0,0,0,0.3); }
          .p-files-close { display: flex !important; }
        }
        @media (max-width: 1024px) {
          /* Header actions (Add Files / Files toggle / Clear Chat) collide
             with the project name well before the files-panel breakpoint
             above -- collapse them into a single "more actions" menu on
             anything narrower than a full desktop window, not just phones. */
          .p-actions-inline { display: none !important; }
          .p-actions-kebab  { display: block !important; }
        }
        @media (max-width: 480px) {
          .p-newline-hint { display: none; }
          /* Give the project name room to breathe on small phones -- drop
             the "My Files" text (keep the arrow), the divider, and the
             folder icon badge, which were crowding it. */
          .p-backlabel, .p-iddivider, .p-idicon { display: none; }
        }
      `}</style>

      {/* ── Header ─────────────────────────────────────────────────────────── */}
      <div style={{ borderBottom: "1px solid var(--app-border)", padding: "10px 18px", display: "flex", alignItems: "center", gap: 10, background: "var(--app-card)", flexShrink: 0, flexWrap: "wrap", rowGap: 8 }}>

        {/* Identity group — kept as one unit so it wraps as a whole line on
            mobile instead of the back button/divider/icon/name each
            wrapping separately and looking scattered. */}
        <div style={{ display: "flex", alignItems: "center", gap: 10, flex: 1, minWidth: 0 }}>
          <button onClick={() => router.push("/dashboard/my-files")} title="Back to My Files"
            style={{ background: "none", border: "none", cursor: "pointer", color: "var(--app-text-muted)", fontSize: 13, padding: "4px 0", display: "flex", alignItems: "center", gap: 4, whiteSpace: "nowrap", flexShrink: 0 }}>
            <span>←</span><span className="p-backlabel"> My Files</span>
          </button>
          <span className="p-iddivider" style={{ color: "var(--app-border)", flexShrink: 0 }}>|</span>
          <div className="p-idicon" style={{ width: 26, height: 26, borderRadius: 7, background: color, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 13, flexShrink: 0 }}>📁</div>
          <span style={{ fontWeight: 700, fontSize: 14, color: "var(--app-text)", flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}>
            {project?.name}
          </span>
        </div>

        {/* ── ACTION BUTTONS (desktop/tablet — inline row) ── */}
        <div className="p-actions-inline" style={{ display: "flex", gap: 7, alignItems: "center", flexShrink: 0 }}>

          {/* ADD FILES — primary CTA, always visible */}
          <button onClick={() => fileInput.current?.click()} disabled={uploading}
            style={{ height: 34, padding: "0 14px", background: color, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 700, cursor: uploading ? "wait" : "pointer", display: "flex", alignItems: "center", gap: 6, opacity: uploading ? 0.7 : 1, whiteSpace: "nowrap" }}>
            {uploading
              ? <><Spinner size={13} color="#fff" /> {uploadPct ?? 0}%</>
              : <><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/></svg> Add Files</>}
          </button>

          {/* File count toggle */}
          <button onClick={() => setShowFiles(o => !o)} className="p-chip"
            style={{ height: 34, padding: "0 12px", borderRadius: 8, border: `1px solid ${showFiles ? color + "55" : "var(--app-border)"}`, background: showFiles ? color + "15" : "none", color: showFiles ? color : "var(--app-text-muted)", fontSize: 12, fontWeight: 600, cursor: "pointer", display: "flex", alignItems: "center", gap: 5, transition: "all 0.15s", whiteSpace: "nowrap" }}>
            📄 {files.length} {showFiles ? "▸" : "◂"}
          </button>

          {/* Clear chat */}
          <button onClick={clearHistory} disabled={clearing || messages.length === 0}
            title="Clear conversation history"
            style={{ height: 34, padding: "0 12px", borderRadius: 8, border: `1px solid ${messages.length > 0 ? "#fca5a5" : "var(--app-border)"}`, background: messages.length > 0 ? "#fef2f2" : "none", color: messages.length > 0 ? "#dc2626" : "var(--app-text-muted)", fontSize: 12, fontWeight: 600, cursor: messages.length > 0 ? "pointer" : "default", display: "flex", alignItems: "center", gap: 5, whiteSpace: "nowrap", transition: "all 0.15s", opacity: messages.length === 0 ? 0.4 : 1 }}>
            {clearing ? <Spinner size={12} color="#dc2626" /> : "🗑️"} Clear Chat
          </button>
        </div>

        {/* ── ACTION MENU (mobile — single button, opens a dropdown) ── */}
        <div ref={menuRef} className="p-actions-kebab" style={{ position: "relative", flexShrink: 0 }}>
          <button onClick={() => setMenuOpen(o => !o)} title="More actions"
            style={{ width: 34, height: 34, borderRadius: 8, border: "1px solid var(--app-border)", background: menuOpen ? "var(--app-hover)" : "none", color: "var(--app-text)", cursor: "pointer", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 16 }}>
            ⋮
          </button>
          {menuOpen && (
            <div style={{ position: "absolute", top: "calc(100% + 6px)", right: 0, minWidth: 190, background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, boxShadow: "0 12px 32px rgba(0,0,0,0.18)", zIndex: 60, overflow: "hidden" }}>
              <button onClick={() => { setMenuOpen(false); fileInput.current?.click(); }} disabled={uploading}
                style={{ width: "100%", padding: "11px 14px", background: "none", border: "none", textAlign: "left", fontSize: 13, fontWeight: 600, color: "var(--app-text)", cursor: uploading ? "wait" : "pointer", display: "flex", alignItems: "center", gap: 8 }}>
                {uploading ? <><Spinner size={13} /> Uploading {uploadPct ?? 0}%</> : <>📤 Add Files</>}
              </button>
              <button onClick={() => { setShowFiles(o => !o); setMenuOpen(false); }}
                style={{ width: "100%", padding: "11px 14px", background: "none", border: "none", borderTop: "1px solid var(--app-border)", textAlign: "left", fontSize: 13, fontWeight: 600, color: "var(--app-text)", cursor: "pointer", display: "flex", alignItems: "center", gap: 8 }}>
                📄 {showFiles ? "Hide" : "View"} Files ({files.length})
              </button>
              <button onClick={() => { clearHistory(); setMenuOpen(false); }} disabled={clearing || messages.length === 0}
                style={{ width: "100%", padding: "11px 14px", background: "none", border: "none", borderTop: "1px solid var(--app-border)", textAlign: "left", fontSize: 13, fontWeight: 600, color: messages.length > 0 ? "#dc2626" : "var(--app-text-muted)", cursor: messages.length > 0 ? "pointer" : "default", display: "flex", alignItems: "center", gap: 8, opacity: messages.length === 0 ? 0.5 : 1 }}>
                {clearing ? <Spinner size={13} color="#dc2626" /> : "🗑️"} Clear Chat
              </button>
            </div>
          )}
        </div>

        <input ref={fileInput} type="file" accept={ACCEPT} multiple style={{ display: "none" }}
          onChange={e => { Array.from(e.target.files || []).forEach(uploadFile); e.target.value = ""; }} />
      </div>

      {/* Upload progress bar under header — z-index above .p-files-panel (200)
          so it's still visible if the mobile files overlay happens to be open
          while a file uploads. */}
      {uploading && uploadPct !== null && (
        <div style={{ padding: "6px 18px", background: color + "0f", borderBottom: "1px solid " + color + "22", position: "relative", zIndex: 210 }}>
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
            <span style={{ fontSize: 11.5, color: "var(--app-text-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: "80%" }}>{uploadName}</span>
            <span style={{ fontSize: 11.5, fontWeight: 700, color: color }}>{uploadPct}%</span>
          </div>
          <div style={{ height: 3, background: "var(--app-border)", borderRadius: 99, overflow: "hidden" }}>
            <div style={{ height: "100%", width: `${uploadPct}%`, background: color, borderRadius: 99, transition: "width 0.2s" }} />
          </div>
        </div>
      )}

      {/* File error */}
      {fileError && (
        <div style={{ padding: "7px 18px", background: "#fef2f2", borderBottom: "1px solid #fecaca", display: "flex", justifyContent: "space-between", fontSize: 12.5, color: "#dc2626" }}>
          {fileError}
          <button onClick={() => setFileError("")} style={{ background: "none", border: "none", cursor: "pointer", color: "#dc2626", fontWeight: 700 }}>✕</button>
        </div>
      )}

      {/* ── Body ───────────────────────────────────────────────────────────── */}
      <div style={{ display: "flex", height: "calc(100vh - 110px)", overflow: "hidden" }}>

        {/* Chat column */}
        <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden", minWidth: 0, minHeight: 0 }}>

          {/* Messages area — minHeight: 0 is load-bearing: without it this flex
              child won't shrink below its content's height, so it never scrolls
              on its own (the scroll-lock JS below would have nothing to act on). */}
          <div ref={scrollContainerRef} onScroll={handleMessagesScroll} onWheel={handleMessagesWheel}
            onTouchStart={handleMessagesTouchStart} onTouchMove={handleMessagesTouchMove}
            style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: "22px 0" }}
            onDragOver={e => { e.preventDefault(); setDragover(true); }}
            onDragLeave={() => setDragover(false)}
            onDrop={handleDrop}>

            {dragover && (
              <div style={{ position: "absolute", inset: 0, zIndex: 50, background: color + "22", border: `3px dashed ${color}`, borderRadius: 16, display: "flex", alignItems: "center", justifyContent: "center", pointerEvents: "none" }}>
                <span style={{ fontSize: 18, fontWeight: 700, color }}>Drop files to add to project</span>
              </div>
            )}

            <div style={{ maxWidth: 740, margin: "0 auto", padding: "0 18px", display: "flex", flexDirection: "column", gap: 18 }}>

              {/* Empty state */}
              {messages.length === 0 && !chatLoading && (
                <div style={{ textAlign: "center", padding: "2rem 1rem", animation: "p-up 0.3s ease" }}>
                  <div style={{ width: 54, height: 54, borderRadius: 16, background: color + "20", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 26, margin: "0 auto 14px" }}>📁</div>
                  <p style={{ fontSize: 18, fontWeight: 700, margin: "0 0 6px", color: "var(--app-text)" }}>{project?.name}</p>
                  {project?.description && <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 18px" }}>{project.description}</p>}

                  {files.length === 0 ? (
                    /* ── Big upload zone when no files yet ── */
                    <div
                      onClick={() => fileInput.current?.click()}
                      onDragOver={e => { e.preventDefault(); setDragover(true); }}
                      onDragLeave={() => setDragover(false)}
                      onDrop={handleDrop}
                      style={{ border: `2px dashed ${color}55`, borderRadius: 16, padding: "32px 24px", cursor: "pointer", background: color + "08", transition: "all 0.18s", maxWidth: 440, margin: "0 auto" }}>
                      <div style={{ fontSize: 32, marginBottom: 10 }}>📂</div>
                      <p style={{ fontSize: 14, fontWeight: 700, color: "var(--app-text)", margin: "0 0 6px" }}>Add files to this project</p>
                      <p style={{ fontSize: 12.5, color: "var(--app-text-muted)", margin: "0 0 16px", lineHeight: 1.5 }}>Drop files here or click to browse<br />PDF · DOCX · CSV · Excel · JSON · Parquet · max 200 MB</p>
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 7, padding: "9px 20px", background: color, color: "#fff", borderRadius: 9, fontSize: 13, fontWeight: 700 }}>
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/></svg>
                        Browse & Upload
                      </div>
                    </div>
                  ) : (
                    <>
                      <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 18px" }}>
                        {files.length} file{files.length !== 1 ? "s" : ""} in project. Ask me anything about them.
                      </p>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, justifyContent: "center" }}>
                        {["Summarize all files", "What are the key findings?", "Create a report and save it", "List important data points"].map(s => (
                          <button key={s} onClick={() => pc.setInput(s)}
                            style={{ padding: "7px 16px", borderRadius: 20, border: `1px solid ${color}44`, background: color + "0d", color, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>
                            {s}
                          </button>
                        ))}
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* Messages */}
              {messages.map((msg, i) => {
                if (msg.streaming && !msg.text) return null;
                const isLastAi = msg.role === "ai" && !messages.slice(i + 1).some(m => m.role === "ai");
                const actionBtnStyle = { background: "none", border: "none", padding: "2px 4px", fontSize: 11, color: "var(--app-text-muted)", cursor: "pointer", transition: "color 0.15s" };
                return (
                <div key={i} style={{ display: "flex", flexDirection: msg.role === "user" ? "row-reverse" : "row", gap: 10, animation: "p-up 0.2s ease" }}>
                  {msg.role === "ai" && (
                    <div style={{ width: 32, height: 32, borderRadius: 10, background: color + "20", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 15, flexShrink: 0, alignSelf: "flex-start", marginTop: 2 }}>🤖</div>
                  )}
                  <div style={{ maxWidth: "78%", display: "flex", flexDirection: "column", alignItems: msg.role === "user" ? "flex-end" : "flex-start" }}>
                    {msg.role === "user" ? (
                      <div style={{ background: `linear-gradient(135deg,${color},${color}cc)`, color: "#fff", padding: "10px 15px", borderRadius: 16, borderBottomRightRadius: 4, fontSize: 14, lineHeight: 1.65, wordBreak: "break-word" }}>
                        {msg.text}
                      </div>
                    ) : (
                      <div className={msg.streaming ? "p-cursor" : ""} style={{ background: "var(--app-card)", border: `1px solid ${msg.isError ? "#fecaca" : "var(--app-border)"}`, borderRadius: 16, borderBottomLeftRadius: 4, padding: "11px 15px", fontSize: 14, lineHeight: 1.78, color: "var(--app-text)", wordBreak: "break-word", maxWidth: "100%" }}>
                        <div className="proj-md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.text}</ReactMarkdown></div>
                        {msg.savedFile && (
                          <div style={{ marginTop: 10, display: "inline-flex", alignItems: "center", gap: 6, background: "#f0fdf4", border: "1px solid #bbf7d0", borderRadius: 8, padding: "5px 11px" }}>
                            <span>💾</span>
                            <span style={{ fontSize: 12, color: "#15803d", fontWeight: 600 }}>Saved:</span>
                            <span style={{ fontSize: 12, color, fontWeight: 700 }}>{msg.savedFile.original_name}</span>
                            <button onClick={() => downloadSavedFile(msg.savedFile)} title="Download"
                              style={{ background: "none", border: "none", padding: "0 2px", fontSize: 13, color, cursor: "pointer", fontWeight: 700 }}>
                              ↓
                            </button>
                          </div>
                        )}
                      </div>
                    )}
                    <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 3, paddingLeft: msg.role === "ai" ? 4 : 0 }}>
                      {msg.time && <span style={{ fontSize: 10, color: "var(--app-text-muted)" }}>{msg.time}</span>}
                      {!msg.streaming && msg.text && <CopyBtn text={msg.text} color={color} />}
                      {!msg.streaming && msg.role === "user" && !chatLoading && (
                        <>
                          <button onClick={() => editMessage(msg)} style={actionBtnStyle}
                            onMouseEnter={e => e.currentTarget.style.color = color}
                            onMouseLeave={e => e.currentTarget.style.color = "var(--app-text-muted)"}>
                            ✏ edit
                          </button>
                          <button onClick={() => retryUserAt(i)} style={actionBtnStyle}
                            onMouseEnter={e => e.currentTarget.style.color = color}
                            onMouseLeave={e => e.currentTarget.style.color = "var(--app-text-muted)"}>
                            ↺ retry
                          </button>
                        </>
                      )}
                      {!msg.streaming && msg.role === "ai" && (isLastAi || msg.isError) && !chatLoading && (
                        <button onClick={() => retryAiAt(i)} style={actionBtnStyle}
                          onMouseEnter={e => e.currentTarget.style.color = color}
                          onMouseLeave={e => e.currentTarget.style.color = "var(--app-text-muted)"}>
                          ↺ retry
                        </button>
                      )}
                    </div>
                  </div>
                </div>
                );
              })}

              {/* Typing indicator — only while waiting for first token */}
              {chatLoading && messages[messages.length - 1]?.streaming && messages[messages.length - 1]?.text === "" && (
                <div style={{ display: "flex", gap: 10, animation: "p-up 0.25s ease" }}>
                  <div style={{ width: 32, height: 32, borderRadius: 10, background: color + "20", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 15, flexShrink: 0, alignSelf: "flex-start", marginTop: 2 }}>🤖</div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                    <div style={{ background: "var(--app-card)", border: `1px solid ${color}44`, borderRadius: 16, borderBottomLeftRadius: 4, padding: "12px 18px", display: "flex", gap: 6, alignItems: "center" }}>
                      {[0, 1, 2].map(n => (
                        <div key={n} style={{ width: 8, height: 8, borderRadius: "50%", background: color, animation: `p-bounce 1.1s ease ${n * 0.18}s infinite` }} />
                      ))}
                    </div>
                    <span style={{ fontSize: 10.5, color: "var(--app-text-muted)", paddingLeft: 4 }}>{messages[messages.length - 1]?.statusText || "Apex is generating…"}</span>
                  </div>
                </div>
              )}
              <div ref={msgEnd} />
            </div>
          </div>

          {/* Saved toast */}
          {savedToast && (
            <div style={{ maxWidth: 740, margin: "0 auto", width: "100%", padding: "0 18px", boxSizing: "border-box" }}>
              <div style={{ padding: "6px 13px", background: "#f0fdf4", border: "1px solid #bbf7d0", borderRadius: 9, display: "flex", alignItems: "center", gap: 7, fontSize: 12.5, marginBottom: 6 }}>
                <span>💾</span>
                <span style={{ color: "#15803d", fontWeight: 600 }}>Saved to project:</span>
                <span style={{ color, fontWeight: 700 }}>{savedToast}</span>
              </div>
            </div>
          )}

          {/* Input */}
          <div style={{ padding: "11px 18px 14px", background: "var(--app-card)", borderTop: "1px solid var(--app-border)" }}>
            <div style={{ maxWidth: 740, margin: "0 auto" }}>
              {(micRecording || micTranscribing || micToast) && (
                <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "0 2px 7px" }}>
                  {micToast ? (
                    <>
                      <span style={{ fontSize: 12 }}>{micToast.ok ? "🎙️" : "⚠️"}</span>
                      <span style={{ fontSize: 12, color: micToast.ok ? "#4ade80" : "#f87171", fontWeight: 600 }}>
                        {micToast.ok ? `Heard: "${micToast.text}"` : micToast.text}
                      </span>
                      {micToast.ok && <span style={{ fontSize: 11, color: "var(--app-text-muted)" }}>· Enter to send</span>}
                    </>
                  ) : (
                    <>
                      <div style={{ width: 6, height: 6, borderRadius: "50%", background: micTranscribing ? "#10b981" : "#ef4444", animation: "micPulse 1.2s ease-in-out infinite" }} />
                      <span style={{ fontSize: 12, color: micTranscribing ? color : "#ef4444", fontWeight: 600 }}>
                        {micTranscribing ? "Transcribing…" : "Recording… speak now"}
                      </span>
                    </>
                  )}
                </div>
              )}
              <form onSubmit={send}>
                <div style={{ border: "1.5px solid var(--app-border)", borderRadius: 14, background: "var(--app-bg)", padding: "9px 12px", display: "flex", alignItems: "flex-end", gap: 10 }}>
                  <textarea ref={textareaRef} value={input}
                    onChange={e => pc.setInput(e.target.value)}
                    onCompositionStart={() => { composingRef.current = true; }}
                    onCompositionEnd={() => { composingRef.current = false; }}
                    onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !composingRef.current) { e.preventDefault(); send(); } }}
                    placeholder={micRecording ? "Speak now…" : micTranscribing ? "Transcribing your voice…" : `Message ${project?.name || "project"}…`}
                    disabled={chatLoading} rows={1}
                    style={{ flex: 1, border: "none", outline: "none", background: "none", color: "var(--app-text)", fontSize: 14, resize: "none", lineHeight: 1.55, fontFamily: "inherit", minHeight: 22, maxHeight: 160, overflowY: "auto" }} />
                  <button type="button" onClick={toggleMic} disabled={micTranscribing} title={micRecording ? "Stop" : "Voice"}
                    style={{ width: 34, height: 34, borderRadius: 9, border: "1px solid var(--app-border)", background: micRecording ? "rgba(16,185,129,0.1)" : "transparent", cursor: micTranscribing ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0, animation: micRecording ? "micPulse 1.2s ease-in-out infinite" : "none" }}>
                    {micTranscribing ? (
                      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                    ) : (
                      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={micRecording ? "#ef4444" : "var(--app-text-muted)"} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/></svg>
                    )}
                  </button>
                  {chatLoading ? (
                    <button type="button" onClick={() => pc.stopGeneration()}
                      style={{ width: 34, height: 34, borderRadius: 9, border: "1px solid #fecaca", background: "#fef2f2", color: "#ef4444", cursor: "pointer", fontSize: 14, display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>■</button>
                  ) : (
                    <button type="submit" disabled={!canSend}
                      style={{ width: 34, height: 34, borderRadius: 9, border: "none", background: canSend ? color : "var(--app-border)", color: "#fff", cursor: canSend ? "pointer" : "default", fontSize: 16, display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0, transition: "background 0.15s" }}>↑</button>
                  )}
                </div>
                <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", rowGap: 4, marginTop: 7, paddingLeft: 2 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7, flexShrink: 0 }}>
                    <ModelPicker selectedModel={selectedModel} onChange={setSelectedModel} loadedModels={loadedModels} availableModels={availableModels} modelsError={modelsError} />
                    {files.length > 0 && <span style={{ fontSize: 11, color: "var(--app-text-muted)" }}>· {files.length} file{files.length !== 1 ? "s" : ""} in context</span>}
                  </div>
                  <span className="p-newline-hint" style={{ fontSize: 11, color: "var(--app-text-muted)", marginLeft: "auto", flexShrink: 0 }}>Shift+Enter for newline</span>
                </div>
              </form>
            </div>
          </div>
        </div>

        {/* ── Files panel (right) ──────────────────────────────────────────────
             Desktop: unchanged inline 270px sidebar (.p-files-backdrop has no
             special styling below 1024px doesn't apply -- plain wrapper div).
             Mobile: same proven backdrop+card modal pattern already used by
             the "Create Project" modal in my-files/page.js, instead of the
             earlier custom position:fixed panel hack. ── */}
        {showFiles && (
        <div className="p-files-backdrop" onClick={e => { if (e.target === e.currentTarget) setShowFiles(false); }}>
          <div className="p-files-panel" style={{ width: 270, borderLeft: "1px solid var(--app-border)", display: "flex", flexDirection: "column", background: "var(--app-card)", flexShrink: 0 }}>
            <div style={{ padding: "12px 14px 10px", borderBottom: "1px solid var(--app-border)", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <span style={{ fontSize: 11.5, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.07em" }}>Project Files</span>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <button onClick={() => fileInput.current?.click()} disabled={uploading}
                  style={{ height: 26, padding: "0 10px", background: color, color: "#fff", border: "none", borderRadius: 6, fontSize: 11, fontWeight: 700, cursor: uploading ? "wait" : "pointer", display: "flex", alignItems: "center", gap: 4 }}>
                  + Add
                </button>
                <button onClick={() => setShowFiles(false)} className="p-files-close" title="Close"
                  style={{ width: 26, height: 26, border: "1px solid var(--app-border)", borderRadius: 6, background: "none", color: "var(--app-text-muted)", cursor: "pointer", fontSize: 13, alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                  ✕
                </button>
              </div>
            </div>

            <div style={{ flex: 1, overflowY: "auto" }}>
              {files.length === 0 ? (
                <div style={{ padding: "1.5rem 14px", textAlign: "center", color: "var(--app-text-muted)", fontSize: 12 }}>
                  <div style={{ fontSize: 26, marginBottom: 8 }}>📄</div>
                  No files yet.<br />Use <strong>Add Files</strong> above to upload.
                </div>
              ) : (
                files.map((f, i) => (
                  <div key={f.id} className="p-file-row"
                    style={{ padding: "9px 12px", borderBottom: i < files.length - 1 ? "1px solid var(--app-border)" : "none", display: "flex", alignItems: "center", gap: 8, transition: "background 0.12s" }}>
                    <div style={{ fontSize: 15, flexShrink: 0 }}>
                      {f.is_transcript ? "💬" : f.ext === ".pptx" || f.ext === ".ppt" ? "📊" : f.ext === ".pdf" ? "📕" : f.type === "tabular" ? "📊" : "📄"}
                    </div>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 12, fontWeight: 600, color: "var(--app-text)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{f.original_name}</div>
                      <div style={{ fontSize: 10, color: "var(--app-text-muted)", marginTop: 2, display: "flex", gap: 5 }}>
                        <span>{f.stored_as === "parquet" ? "Parquet" : f.ext?.replace(".", "").toUpperCase()}</span>
                        <span>·</span><span>{fmtSize(f.stored_size)}</span>
                        {f.rows && <><span>·</span><span>{Number(f.rows).toLocaleString()} rows</span></>}
                      </div>
                    </div>
                    <button title="Download" onClick={async () => {
                        const hdrs = {}; if (session?.user?.email) hdrs["X-User-Email"] = session.user.email;
                        const r = await fetch(`/api/projects/${id}/files/${f.id}/download`, { credentials: "include", headers: hdrs });
                        const blob = await r.blob();
                        const url = URL.createObjectURL(blob);
                        const a = document.createElement("a"); a.href = url; a.download = f.original_name; a.click();
                        URL.revokeObjectURL(url);
                      }}
                      style={{ width: 22, height: 22, border: "1px solid var(--app-border)", borderRadius: 5, background: "none", color: "var(--app-text-muted)", cursor: "pointer", fontSize: 13, display: "flex", alignItems: "center", justifyContent: "center", transition: "all 0.15s", flexShrink: 0 }}>
                      ↓
                    </button>
                    <button className="p-del-btn" onClick={() => deleteFile(f.id)} disabled={deletingFid === f.id}
                      style={{ width: 22, height: 22, border: "1px solid var(--app-border)", borderRadius: 5, background: "none", color: "var(--app-text-muted)", cursor: "pointer", fontSize: 11, display: "flex", alignItems: "center", justifyContent: "center", transition: "all 0.15s", flexShrink: 0 }}>
                      {deletingFid === f.id ? <Spinner size={9} /> : "✕"}
                    </button>
                  </div>
                ))
              )}
            </div>

            <div style={{ padding: "8px 12px", borderTop: "1px solid var(--app-border)", fontSize: 10.5, color: "var(--app-text-muted)", lineHeight: 1.5 }}>
              All files are always in AI context. CSV/Excel → Parquet auto.
            </div>
          </div>
        </div>
        )}
      </div>
    </>
  );
}
