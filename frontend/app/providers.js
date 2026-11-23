"use client";
import { SessionProvider, useSession } from "next-auth/react";
import { ThemeProvider } from "next-themes";
import { createContext, useContext, useState, useRef, useCallback, useEffect } from "react";
import { ParquetConverterProvider } from "@/app/dashboard/parquet-converter/context";

// ── Global PO Tracker Context ──────────────────────────────────────────────
export const POTrackerContext = createContext({});

export function usePOTracker() {
  return useContext(POTrackerContext);
}

function POTrackerProvider({ children }) {
  const { data: session } = useSession();
  const [poData, setPoData] = useState(null);
  const [poLoading, setPoLoading] = useState(false);
  const [poError, setPoError] = useState("");
  const [poBrand, setPoBrand] = useState("JBL");
  const [poFile, setPoFile] = useState(null);
  const abortRef = useRef(null);
  const emailRef = useRef(undefined);

  // Wipe any cached report the moment the logged-in account changes, so one
  // user's data never bleeds into another session sharing the same browser tab.
  // Ignore null/loading renders entirely (see the matching fix + comment on
  // ChatProvider's email-switch effect below) -- a transient refetch blip must
  // never be captured as the baseline, or the next real-email render falsely
  // looks like an account switch and wipes an in-progress upload.
  useEffect(() => {
    const email = session?.user?.email || null;
    if (!email) return;
    if (emailRef.current === undefined) { emailRef.current = email; return; }
    if (emailRef.current !== email) {
      emailRef.current = email;
      setPoData(null);
      try { sessionStorage.removeItem("po_tracker_data"); } catch {}
    }
  }, [session?.user?.email]);

  const uploadReport = useCallback(async (brand, file) => {
    if (!file) { setPoError("Please choose a PO Excel file first."); return; }
    if (abortRef.current) abortRef.current.abort();
    abortRef.current = new AbortController();
    setPoLoading(true); setPoError(""); setPoData(null);
    try {
      const form = new FormData();
      form.append("brand", brand);
      form.append("file", file);
      const res = await fetch("/po-tracker/upload-report", {
        method: "POST", credentials: "include", body: form, signal: abortRef.current.signal,
      });
      const data = await res.json();
      if (data.error) { setPoError(data.error); return; }
      setPoData(data);
      try {
        sessionStorage.setItem("po_tracker_data", JSON.stringify({ data, brand, email: session?.user?.email || null }));
      } catch {}
    } catch(e) {
      if (e.name !== "AbortError") setPoError("Failed: " + e.message);
    } finally { setPoLoading(false); }
  }, [session]);

  return (
    <POTrackerContext.Provider value={{ poData, setPoData, poLoading, poError, poBrand, setPoBrand, poFile, setPoFile, uploadReport }}>
      {children}
    </POTrackerContext.Provider>
  );
}

// ── Persistent Multi-Channel Chat Context ───────────────────────────────────
// Each chat "channel" (general / sap / summarize / document / myfiles) keeps its
// messages + in-flight streaming alive here, in a provider mounted once at the
// app root — so navigating to a different chat page never aborts a response
// mid-generation or wipes the conversation. Coming back just re-renders whatever
// state is already sitting in this context.
const CHAT_CHANNEL_IDS = ["general", "sap", "summarize", "document", "myfiles"];

function emptyChannel() {
  return {
    messages: [], input: "", loading: false,
    attachedFiles: [], hubFiles: [], selectedHubFile: null,
    savedFileToast: null, historyLoaded: false,
  };
}

export const ChatContext = createContext({});

// Team agent channels ("agent:<id>") aren't in CHAT_CHANNEL_IDS — they're
// created on first use and their history restored from the server.
const isAgentChannel = (id) => typeof id === "string" && id.startsWith("agent:");

export function useChatChannel(channelId) {
  const ctx = useContext(ChatContext);
  const ensureChannel = ctx.ensureChannel;
  useEffect(() => { if (isAgentChannel(channelId)) ensureChannel?.(channelId); }, [channelId, ensureChannel]);
  const channel = ctx.channels?.[channelId] || emptyChannel();
  return {
    ...channel,
    setInput: (v) => ctx.patchChannel(channelId, { input: v }),
    setAttachedFiles: (updater) => ctx.patchChannel(channelId, prev => ({
      attachedFiles: typeof updater === "function" ? updater(prev.attachedFiles) : updater,
    })),
    setSelectedHubFile: (f) => ctx.patchChannel(channelId, { selectedHubFile: f }),
    setHubFiles: (files) => ctx.patchChannel(channelId, { hubFiles: files }),
    dismissSavedToast: () => ctx.patchChannel(channelId, { savedFileToast: null }),
    sendMessage: (opts) => ctx.sendMessage(channelId, opts),
    stopGeneration: () => ctx.stopGeneration(channelId),
    clearChannel: () => ctx.clearChannel(channelId),
    regenerateFrom: (messages) => ctx.patchChannel(channelId, { messages }),
  };
}

function ChatProvider({ children }) {
  const { data: session } = useSession();
  const userEmail = session?.user?.email || null;
  const [channels, setChannels] = useState(() => {
    const init = {};
    CHAT_CHANNEL_IDS.forEach(id => { init[id] = emptyChannel(); });
    return init;
  });
  const abortRefs = useRef({});
  const emailRef = useRef(undefined);

  const patchChannel = useCallback((id, patch) => {
    setChannels(prev => ({
      ...prev,
      [id]: { ...(prev[id] || emptyChannel()), ...(typeof patch === "function" ? patch(prev[id] || emptyChannel()) : patch) },
    }));
  }, []);

  // Wipe every channel the moment the logged-in account changes, so one user's
  // conversation never bleeds into another session sharing the same browser tab.
  // NextAuth refetches the session on window focus (SessionProvider has
  // refetchOnWindowFocus), and that refetch can render `userEmail` as null for
  // a tick even when nothing actually changed -- confirmed via live trace to
  // flicker null/real-email repeatedly during a long request (e.g. while a
  // native file-picker dialog has focus). The old guard still captured that
  // transient null as its baseline ref value, so the very next real-email
  // render looked like a "switch" and aborted every in-flight request. Fix:
  // never touch emailRef on a null/loading render at all -- only compare real
  // email against a previously-seen real email.
  useEffect(() => {
    if (!userEmail) return;
    if (emailRef.current === undefined) { emailRef.current = userEmail; return; }
    if (emailRef.current !== userEmail) {
      emailRef.current = userEmail;
      Object.values(abortRefs.current).forEach(c => c?.abort());
      abortRefs.current = {};
      const fresh = {};
      CHAT_CHANNEL_IDS.forEach(id => { fresh[id] = emptyChannel(); });
      setChannels(fresh);
    }
  }, [userEmail]);

  // Restore per-channel history (localStorage first, then server for general/sap)
  useEffect(() => {
    if (!userEmail) return;
    CHAT_CHANNEL_IDS.forEach(id => {
      setChannels(prev => {
        if (prev[id].historyLoaded) return prev;
        try {
          const cached = localStorage.getItem(`apex_chat_${id}_${userEmail}`);
          if (cached) return { ...prev, [id]: { ...prev[id], messages: JSON.parse(cached), historyLoaded: true } };
        } catch {}
        return prev;
      });
      if (id === "general" || id === "sap") {
        fetch(`/api/sales/history?use_case=${id}`, { credentials: "include" })
          .then(r => r.json())
          .then(data => {
            patchChannel(id, prev => {
              if (prev.historyLoaded) return {};
              const msgs = (data.history || []).flatMap(h => [
                { role: "user", text: h.user || h.input || "" },
                { role: "ai", text: h.assistant || h.answer || "", rows: null },
              ]).filter(m => m.text);
              return { messages: msgs.length ? msgs : prev.messages, historyLoaded: true };
            });
          }).catch(() => patchChannel(id, { historyLoaded: true }));
      } else {
        patchChannel(id, prev => (prev.historyLoaded ? {} : { historyLoaded: true }));
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userEmail]);

  // Agent channel: restore its conversation (localStorage first, then server).
  const ensureChannel = useCallback((id) => {
    if (!userEmail) return;
    let cached = null;
    try { cached = JSON.parse(localStorage.getItem(`apex_chat_${id}_${userEmail}`) || "null"); } catch {}
    if (cached) {
      patchChannel(id, prev => (prev.historyLoaded ? {} : { messages: cached, historyLoaded: true }));
      return;
    }
    fetch(`/api/sales/history?use_case=${encodeURIComponent(id)}`, { credentials: "include" })
      .then(r => r.json())
      .then(data => patchChannel(id, prev => {
        if (prev.historyLoaded) return {};
        const msgs = (data.history || []).flatMap(h => [
          { role: "user", text: h.user || h.input || "" },
          { role: "ai", text: h.assistant || h.answer || "", rows: null },
        ]).filter(m => m.text);
        return { messages: msgs.length ? msgs : prev.messages, historyLoaded: true };
      }))
      .catch(() => patchChannel(id, { historyLoaded: true }));
  }, [userEmail, patchChannel]);

  // Persist per-channel messages
  useEffect(() => {
    if (!userEmail) return;
    Object.keys(channels).forEach(id => {
      const ch = channels[id];
      if (ch.historyLoaded && ch.messages.length > 0) {
        try { localStorage.setItem(`apex_chat_${id}_${userEmail}`, JSON.stringify(ch.messages)); } catch {}
      }
    });
  }, [channels, userEmail]);

  function now() { return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }

  // Reads an SSE response body from any of the assistant streaming routes.
  // 'step' events (e.g. "Querying SAP HANA...") show what Apex is doing right
  // now, 't' events are answer tokens, and 'done' carries the finalized answer.
  // Returns true once a 'done' event was seen, false if the stream just closed
  // (e.g. a proxy timeout) without ever sending one.
  async function readSSE(res, { onStep, onToken, onDone }) {
    if (!res.ok || !res.body) throw new Error("Server error");
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) return false;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith("data: ")) continue;
        const raw = line.slice(6).trim();
        if (!raw) continue;
        let evt; try { evt = JSON.parse(raw); } catch { continue; }
        if (evt.error) { const e = new Error(evt.error); e.fromServer = true; throw e; }
        if (evt.step) onStep(evt.step);
        if (evt.t) onToken(evt.t);
        if (evt.done) { onDone(evt); return true; }
      }
    }
  }

  const sendMessage = useCallback(async (channelId, { text, useCase, model, attachedFiles = [], selectedHubFile = null }) => {
    const msg = (text || "").trim();
    if (!msg && !(attachedFiles?.length)) return;

    const hubLabel = channelId === "myfiles" && selectedHubFile ? ` [🗂️ ${selectedHubFile.original_name}]` : "";
    const fileLabel = attachedFiles?.length > 0 ? ` [📎 ${attachedFiles.map(f => f.name).join(", ")}]` : "";
    patchChannel(channelId, prev => ({
      messages: [...prev.messages, { role: "user", text: msg + hubLabel + fileLabel, time: now() }],
      loading: true, input: "",
    }));

    const ctrl = new AbortController();
    abortRefs.current[channelId] = ctrl;

    const aiTime = now();
    patchChannel(channelId, prev => ({ messages: [...prev.messages, { role: "ai", text: "", time: aiTime, streaming: true }] }));

    const onStep = (step) => patchChannel(channelId, prev => {
      const copy = [...prev.messages];
      const last = copy[copy.length - 1];
      if (last?.streaming) copy[copy.length - 1] = { ...last, step };
      return { messages: copy };
    });
    const onToken = (t) => patchChannel(channelId, prev => {
      const copy = [...prev.messages];
      const last = copy[copy.length - 1];
      if (last?.streaming) copy[copy.length - 1] = { ...last, text: last.text + t, step: undefined };
      return { messages: copy };
    });
    const onDone = (evt) => {
      const cleanText = evt.clean || "";
      const nextActions = evt.next_actions || [];
      const savedFile = evt.saved_file || null;
      const finalText = cleanText || (savedFile ? "Document created and saved to My Files." : "No response.");
      patchChannel(channelId, prev => {
        const copy = [...prev.messages];
        const last = copy[copy.length - 1];
        if (last?.streaming) copy[copy.length - 1] = { role: "ai", text: finalText, time: now(), suggestions: nextActions, savedFile };
        return { messages: copy, savedFileToast: savedFile ? { name: savedFile.original_name } : prev.savedFileToast, attachedFiles: [] };
      });
      if (savedFile) {
        setTimeout(() => patchChannel(channelId, { savedFileToast: null }), 5000);
        fetch("/api/filehub/list", { credentials: "include" }).then(r => r.json()).then(d => patchChannel(channelId, { hubFiles: d.files || [] })).catch(() => {});
      }
    };

    try {
      let res;
      // ── File-based modes: My Files hub query, or a freshly attached file ──
      if (channelId === "myfiles" && selectedHubFile) {
        res = await fetch("/api/filehub/query-stream", {
          method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ file_id: selectedHubFile.id, input: msg, model }), signal: ctrl.signal,
        });
      } else if (channelId === "myfiles" || attachedFiles?.length > 0) {
        const form = new FormData();
        form.append("input", msg); form.append("use_case", useCase); form.append("model", model);
        attachedFiles.forEach(f => form.append("file", f));
        res = await fetch("/api/assistant/stream-file", { method: "POST", credentials: "include", body: form, signal: ctrl.signal });
      } else {
        // ── Text modes: general, sap, summarize ─────────────────────────────
        res = await fetch("/api/assistant/stream", {
          method: "POST", credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ input: msg, use_case: useCase, model }),
          signal: ctrl.signal,
        });
      }

      const gotDone = await readSSE(res, { onStep, onToken, onDone });
      if (!gotDone) {
        // Connection closed without ever sending a 'done' event — happens on very
        // long responses if a proxy/network hop times out mid-stream. Finalize with
        // whatever text already streamed in instead of leaving the cursor blinking forever.
        patchChannel(channelId, prev => {
          const copy = [...prev.messages];
          const last = copy[copy.length - 1];
          if (last?.streaming) copy[copy.length - 1] = { role: "ai", text: last.text || "_Response stopped._", time: now() };
          return { messages: copy };
        });
      }
    } catch (err) {
      if (err?.name !== "AbortError") {
        const isSession = err?.message?.toLowerCase().includes("session");
        const errText = err?.fromServer ? err.message : isSession ? "Session expired — please sign out and sign in again." : "Could not reach server. Please retry.";
        patchChannel(channelId, prev => {
          const copy = [...prev.messages];
          const last = copy[copy.length - 1];
          if (last?.streaming && last.text) {
            // Connection dropped after the answer had already streamed in full —
            // keep the visible text instead of wiping it with a generic error.
            copy[copy.length - 1] = { role: "ai", text: last.text, time: now() };
          } else if (last?.streaming) {
            copy[copy.length - 1] = { role: "ai", text: errText, time: now(), isError: true };
          } else {
            copy.push({ role: "ai", text: errText, time: now(), isError: true });
          }
          return { messages: copy };
        });
      } else {
        patchChannel(channelId, prev => {
          const copy = [...prev.messages];
          const last = copy[copy.length - 1];
          if (last?.streaming) copy[copy.length - 1] = { role: "ai", text: last.text || "_Response stopped._", time: now() };
          return { messages: copy };
        });
      }
    } finally {
      patchChannel(channelId, { loading: false });
      delete abortRefs.current[channelId];
    }
  }, [patchChannel]);

  const stopGeneration = useCallback((channelId) => {
    abortRefs.current[channelId]?.abort();
    patchChannel(channelId, { loading: false });
  }, [patchChannel]);

  const clearChannel = useCallback(async (channelId) => {
    if (channelId === "general" || channelId === "sap" || isAgentChannel(channelId)) {
      await fetch(`/api/sales/history?use_case=${encodeURIComponent(channelId)}`, { method: "DELETE", credentials: "include" }).catch(() => {});
    }
    patchChannel(channelId, { messages: [] });
    try { if (userEmail) localStorage.removeItem(`apex_chat_${channelId}_${userEmail}`); } catch {}
  }, [patchChannel, userEmail]);

  const value = { channels, patchChannel, sendMessage, stopGeneration, clearChannel, ensureChannel };
  return <ChatContext.Provider value={value}>{children}</ChatContext.Provider>;
}

// ── Persistent Per-Project ("Doc") Chat Context ─────────────────────────────
// Same idea as ChatProvider above, but keyed by project id (dynamic, not a
// fixed list) since a user can have many projects. Keeps each project's
// conversation + in-flight streaming alive across navigation, including
// switching between two different projects.
function emptyProjectChannel() {
  return { messages: null, input: "", loading: false }; // messages: null = not loaded yet
}

export const ProjectChatContext = createContext({});

export function useProjectChat(projectId) {
  const ctx = useContext(ProjectChatContext);
  const channel = ctx.channels?.[projectId] || emptyProjectChannel();
  return {
    ...channel,
    setInput: (v) => ctx.patch(projectId, { input: v }),
    setMessages: (updater) => ctx.patch(projectId, prev => ({
      messages: typeof updater === "function" ? updater(prev.messages || []) : updater,
    })),
    sendMessage: (opts) => ctx.sendMessage(projectId, opts),
    stopGeneration: () => ctx.stopGeneration(projectId),
  };
}

function ProjectChatProvider({ children }) {
  const { data: session } = useSession();
  const [channels, setChannels] = useState({});
  const abortRefs = useRef({});

  const patch = useCallback((id, p) => {
    setChannels(prev => ({
      ...prev,
      [id]: { ...(prev[id] || emptyProjectChannel()), ...(typeof p === "function" ? p(prev[id] || emptyProjectChannel()) : p) },
    }));
  }, []);

  function nowStr() {
    const d = new Date();
    return `${d.getHours()}:${String(d.getMinutes()).padStart(2, "0")}`;
  }

  const sendMessage = useCallback(async (projectId, { text, model }) => {
    const msg = (text || "").trim();
    if (!msg) return;

    const userTime = nowStr();
    patch(projectId, prev => ({ messages: [...(prev.messages || []), { role: "user", text: msg, time: userTime }], loading: true, input: "" }));

    const ctrl = new AbortController();
    abortRefs.current[projectId] = ctrl;
    const hdrs = { "Content-Type": "application/json" };
    if (session?.user?.email) hdrs["X-User-Email"] = session.user.email;

    const aiTime = nowStr();
    patch(projectId, prev => ({ messages: [...(prev.messages || []), { role: "ai", text: "", time: aiTime, streaming: true }] }));

    try {
      const res = await fetch(`/api/projects/${projectId}/chat`, {
        method: "POST", credentials: "include", headers: hdrs,
        body: JSON.stringify({ input: msg, model }), signal: ctrl.signal,
      });
      if (!res.ok || !res.body) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || "Server error");
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop();
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          const raw = line.slice(6).trim();
          if (!raw) continue;
          let evt; try { evt = JSON.parse(raw); } catch { continue; }
          if (evt.error) { const e = new Error(evt.error); e.fromServer = true; throw e; }
          if (evt.status) {
            patch(projectId, prev => {
              const copy = [...(prev.messages || [])];
              const last = copy[copy.length - 1];
              if (last?.streaming) copy[copy.length - 1] = { ...last, statusText: evt.status };
              return { messages: copy };
            });
          }
          if (evt.t) {
            patch(projectId, prev => {
              const copy = [...(prev.messages || [])];
              const last = copy[copy.length - 1];
              if (last?.streaming) copy[copy.length - 1] = { ...last, text: last.text + evt.t };
              return { messages: copy };
            });
          }
          if (evt.done) {
            const cleanText = evt.clean || "";
            const savedFile = evt.saved_file || null;
            const finalText = cleanText || (savedFile ? "Document created and saved to your project." : "No response.");
            patch(projectId, prev => {
              const copy = [...(prev.messages || [])];
              const last = copy[copy.length - 1];
              if (last?.streaming) copy[copy.length - 1] = { role: "ai", text: finalText, time: nowStr(), savedFile };
              return { messages: copy };
            });
            return; // answer fully received — don't wait on the reader to also report closed
          }
        }
      }
      // Connection closed without ever sending a 'done' event — happens on very
      // long responses if a proxy/network hop times out mid-stream. Finalize with
      // whatever text already streamed in instead of leaving the cursor blinking forever.
      patch(projectId, prev => {
        const copy = [...(prev.messages || [])];
        const last = copy[copy.length - 1];
        if (last?.streaming) copy[copy.length - 1] = { role: "ai", text: last.text || "_Response stopped._", time: nowStr() };
        return { messages: copy };
      });
    } catch (err) {
      if (err?.name !== "AbortError") {
        const errText = err?.fromServer ? err.message : "Could not reach server. Please retry.";
        patch(projectId, prev => {
          const copy = [...(prev.messages || [])];
          const last = copy[copy.length - 1];
          if (last?.streaming && last.text) {
            copy[copy.length - 1] = { role: "ai", text: last.text, time: nowStr() };
          } else if (last?.streaming) {
            copy[copy.length - 1] = { role: "ai", text: errText, time: nowStr(), isError: true };
          } else {
            copy.push({ role: "ai", text: errText, time: nowStr(), isError: true });
          }
          return { messages: copy };
        });
      }
    } finally {
      patch(projectId, { loading: false });
      delete abortRefs.current[projectId];
    }
  }, [patch, session]);

  const stopGeneration = useCallback((projectId) => {
    abortRefs.current[projectId]?.abort();
    patch(projectId, { loading: false });
  }, [patch]);

  const value = { channels, patch, sendMessage, stopGeneration };
  return <ProjectChatContext.Provider value={value}>{children}</ProjectChatContext.Provider>;
}

export default function Providers({ children }) {
  return (
    <SessionProvider refetchOnWindowFocus={true}>
      <ThemeProvider attribute="class" defaultTheme="light" enableSystem={false} disableTransitionOnChange>
        <POTrackerProvider>
          <ChatProvider>
            <ProjectChatProvider>
              <ParquetConverterProvider>
                {children}
              </ParquetConverterProvider>
            </ProjectChatProvider>
          </ChatProvider>
        </POTrackerProvider>
      </ThemeProvider>
    </SessionProvider>
  );
}