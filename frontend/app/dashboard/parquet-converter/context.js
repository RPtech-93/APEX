"use client";
// Parquet Converter state lives here, in a provider mounted once at the app
// root (see app/providers.js) — so navigating to another page and back
// doesn't unmount this component and wipe the uploaded file / converted
// data / DuckDB-WASM engine, the same pattern used for chat (ChatProvider).
import { createContext, useContext, useState, useRef, useCallback, useEffect } from "react";
import * as XLSX from "xlsx";
import { useSession } from "next-auth/react";

export const LARGE_FILE_THRESHOLD = 10 * 1024 * 1024;
// Fallbacks only — the real numbers come from GET /parquet/limits (backend env PARQUET_MAX_BYTES etc.)
const DEFAULT_LIMITS = {
  max_bytes: 5 * 1024 * 1024 * 1024,        // CSV / TSV / .xlsx / .zip — streamed on the server
  inmem_max_bytes: 500 * 1024 * 1024,       // .xls / .json — parsed in memory
  chunk_bytes: 8 * 1024 * 1024,
  browser_max_bytes: 10 * 1024 * 1024,
  stream_exts: [".csv", ".tsv", ".xlsx", ".xlsm", ".zip"],
};
const BLOB_MAX = 300 * 1024 * 1024;          // bigger results are downloaded directly, not held in the tab
const RESUME_KEY = "parquet_resume_v1";
const HISTORY_MAX = 20;
export const VIEW_PAGE_SIZE = 100;
const VIEWER_FILE = "apex_viewer.parquet";

function inferType(v) {
  if (v === null || v === "") return "string";
  if (typeof v === "boolean") return "bool";
  if (v instanceof Date) return "date";
  if (typeof v === "number") return "float";
  if (!isNaN(v) && v !== "") return "float";
  return "string";
}

function fmtBytes(n) {
  return n >= 1073741824 ? `${(n / 1073741824).toFixed(1)} GB` : `${Math.round(n / 1048576)} MB`;
}
function extOf(name) { const m = /\.[^.]+$/.exec(name || ""); return m ? m[0].toLowerCase() : ""; }
function loadResume() { try { return JSON.parse(localStorage.getItem(RESUME_KEY) || "{}"); } catch { return {}; } }
function saveResume(map) { try { localStorage.setItem(RESUME_KEY, JSON.stringify(map)); } catch { } }
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

function historyKey(email) { return `parquet_history_v2_${email}`; }
function loadHistory(email) {
  if (!email) return [];
  try { return JSON.parse(localStorage.getItem(historyKey(email)) || "[]"); } catch { return []; }
}
function saveHistory(email, entry) {
  if (!email) return;
  try {
    const updated = [entry, ...loadHistory(email)].slice(0, HISTORY_MAX);
    localStorage.setItem(historyKey(email), JSON.stringify(updated));
  } catch { }
}
function clearHistoryEntries(email) {
  try { localStorage.removeItem(historyKey(email)); } catch { }
}
function cleanLegacyHistory() {
  ["parquet_history", "parquet_history_v1"].forEach(k => { try { localStorage.removeItem(k); } catch { } });
}

const ParquetConverterContext = createContext(null);

export function useParquetConverter() {
  return useContext(ParquetConverterContext);
}

export function ParquetConverterProvider({ children }) {
  const { data: session } = useSession();
  const userEmail = session?.user?.email || null;

  const [stage, setStage] = useState("upload");
  const [dbReady, setDbReady] = useState(false);
  const [dbError, setDbError] = useState(false);
  const [dragover, setDragover] = useState(false);
  const [showPaste, setShowPaste] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [search, setSearch] = useState("");

  // File loading
  const [loadingFileName, setLoadingFileName] = useState("");
  const [loadElapsed, setLoadElapsed] = useState(0);
  const loadTimerRef = useRef(null);

  // Chunked upload
  const [uploadProgress, setUploadProgress] = useState(0);
  const [uploadedBytes, setUploadedBytes] = useState(0);
  const [totalUploadBytes, setTotalUploadBytes] = useState(0);
  const abortRef = useRef(false);

  // Forge
  const [forgeProgress, setForgeProgress] = useState(0);
  const [forgeStep, setForgeStep] = useState("");
  const [forgeDuration, setForgeDuration] = useState(null);

  // Errors (shown as a banner on the page, not as browser alerts)
  const [error, setError] = useState(null);
  const limitsRef = useRef(DEFAULT_LIMITS);
  const [limits, setLimits] = useState(DEFAULT_LIMITS);

  // Server job (big files): id, output files, save-to-My-Files state
  const jobRef = useRef(null);
  const [jobOutputs, setJobOutputs] = useState(null);   // [{name, rows, cols, size, url, source, sheet}]
  const [jobInfo, setJobInfo] = useState(null);         // {rows, padded, joined, joined_cols, skipped, seconds}
  const [saveState, setSaveState] = useState({});
  const savedIdsRef = useRef({});                       // {all|index|"blob"|"sheet<i>": My Files id} — no duplicate saves       // {all|index: "saving"|"saved"|error message}
  const [resumeNote, setResumeNote] = useState("");
  const [forgeStartedAt, setForgeStartedAt] = useState(null);

  // Data
  const [data, setData] = useState([]);
  const [schema, setSchema] = useState([]);
  const [currentFile, setCurrentFile] = useState({ name: "data.parquet", size: 0, originalName: "", parseMs: 0 });
  const [result, setResult] = useState(null);
  const [multiSheets, setMultiSheets] = useState(null); // [{name,filename,url,rows,cols,size}]

  // History
  const [history, setHistory] = useState([]);
  const [showHistory, setShowHistory] = useState(false);

  // Viewer
  const [viewCols, setViewCols] = useState([]);
  const [viewRows, setViewRows] = useState([]);
  const [viewTotal, setViewTotal] = useState(0);
  const [viewPage, setViewPage] = useState(0);
  const [viewSort, setViewSort] = useState({ col: null, dir: "ASC" });
  const [viewSearch, setViewSearch] = useState("");
  const [viewLoading, setViewLoading] = useState(false);
  const viewColsRef = useRef([]);

  // Validation
  const [validationData, setValidationData] = useState(null);
  const viewSearchTimer = useRef(null);

  const dbRef = useRef(null);
  const fileInputRef = useRef(null);

  // ── Init ───────────────────────────────────────────────────────────────────
  useEffect(() => { cleanLegacyHistory(); }, []);
  useEffect(() => { if (userEmail) setHistory(loadHistory(userEmail)); }, [userEmail]);

  // Lazy, idempotent — this provider is mounted once at the app root (like
  // ChatProvider) so state survives page navigation, but that means we must
  // NOT auto-start loading the DuckDB WASM engine on every page. Instead the
  // parquet-converter page calls ensureEngine() on its own mount; the guard
  // ref makes repeat calls (e.g. re-visiting the page) a no-op.
  const engineStartedRef = useRef(false);
  const ensureEngine = useCallback(() => {
    fetch("/parquet/limits", { cache: "no-store" })
      .then(r => (r.ok ? r.json() : null))
      .then(l => { if (l && l.max_bytes) { limitsRef.current = { ...DEFAULT_LIMITS, ...l }; setLimits(limitsRef.current); } })
      .catch(() => { });
    if (engineStartedRef.current) return;
    engineStartedRef.current = true;
    (async () => {
      try {
        const duckdb = await import("@duckdb/duckdb-wasm");
        const BUNDLES = {
          mvp: { mainModule: "/duckdb/duckdb-mvp.wasm", mainWorker: "/duckdb/duckdb-browser-mvp.worker.js" },
          eh:  { mainModule: "/duckdb/duckdb-eh.wasm",  mainWorker: "/duckdb/duckdb-browser-eh.worker.js"  },
        };
        const bundle = await duckdb.selectBundle(BUNDLES);
        const worker = new Worker(bundle.mainWorker);
        const db = new duckdb.AsyncDuckDB(new duckdb.ConsoleLogger(), worker);
        await db.instantiate(bundle.mainModule, bundle.pthreadWorker);
        dbRef.current = db;
        setDbReady(true);
      } catch (e) {
        console.error("DuckDB init failed", e);
        setDbError(true);
      }
    })();
  }, []);

  // Debounced viewer search
  useEffect(() => {
    if (stage !== "viewer") return;
    clearTimeout(viewSearchTimer.current);
    viewSearchTimer.current = setTimeout(() => {
      runViewQuery(0, viewSort, viewSearch);
    }, 350);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewSearch]);

  // ── Timer ──────────────────────────────────────────────────────────────────
  function startLoadTimer(filename) {
    setLoadingFileName(filename); setLoadElapsed(0); setStage("loading");
    loadTimerRef.current = setInterval(() => setLoadElapsed(t => t + 1), 100);
  }
  function stopLoadTimer() { clearInterval(loadTimerRef.current); loadTimerRef.current = null; }

  // ── Process (browser) ──────────────────────────────────────────────────────
  function processData(json, fileInfo) {
    stopLoadTimer();
    if (!json.length) { setStage("upload"); setError("The file has no rows."); return; }
    const keys = Object.keys(json[0]);
    setData(json);
    setSchema(keys.map(k => ({ name: k, orig: k, type: inferType(json.find(r => r[k] !== "")?.[k]) })));
    setCurrentFile(f => ({ ...f, ...fileInfo }));
    setStage("editor");
  }

  // ── Chunked server upload ──────────────────────────────────────────────────
  // Resumable: the upload id is remembered per file (name + size + date), so picking the same file
  // again after a network drop sends only the missing chunks. Each chunk is retried 4 times.
  async function uploadToServer(file) {
    abortRef.current = false;
    setError(null); setResumeNote("");
    const L = limitsRef.current;
    const ext = extOf(file.name);
    const streamed = L.stream_exts.includes(ext);
    const limit = streamed ? L.max_bytes : L.inmem_max_bytes;
    if (file.size > limit) {
      setError(`File too large: ${fmtBytes(file.size)}. The limit for ${ext || "this"} files is ${fmtBytes(limit)}.`
        + (streamed ? "" : ` Save it as .xlsx or CSV (or zip it) to convert files up to ${fmtBytes(L.max_bytes)}.`));
      return;
    }
    const CHUNK = L.chunk_bytes;
    const totalChunks = Math.max(1, Math.ceil(file.size / CHUNK));
    const baseName = file.name.replace(/\.[^/.]+$/, "");
    const fp = `${userEmail || ""}|${file.name}|${file.size}|${file.lastModified}`;

    // resume an earlier, unfinished upload of the same file
    const resume = loadResume();
    let uploadId = resume[fp];
    let have = new Set();
    if (uploadId) {
      try {
        const r = await fetch(`/parquet/chunks/${uploadId}`, { cache: "no-store" });
        const j = await r.json();
        if (r.ok && !j.started && j.total_chunks === totalChunks) {
          for (const i of j.received) {
            const want = i === totalChunks - 1 ? file.size - i * CHUNK : CHUNK;
            if (j.sizes[String(i)] === want) have.add(i);
          }
        } else uploadId = null;
      } catch { uploadId = null; }
    }
    if (!uploadId) {
      uploadId = Math.random().toString(36).substring(2) + Date.now().toString(36);
      have = new Set();
    }
    resume[fp] = uploadId; saveResume(resume);
    jobRef.current = uploadId;

    setCurrentFile({ name: baseName + ".parquet", size: file.size, originalName: file.name, parseMs: 0 });
    setTotalUploadBytes(file.size); setJobOutputs(null); setJobInfo(null); setSaveState({}); savedIdsRef.current = {};
    setResult(null); setMultiSheets(null);
    let bytesSent = 0;
    for (const i of have) bytesSent += Math.min(CHUNK, file.size - i * CHUNK);
    if (have.size) setResumeNote(`Resuming — ${fmtBytes(bytesSent)} was already uploaded earlier.`);
    setUploadedBytes(bytesSent); setUploadProgress(Math.round((bytesSent / Math.max(file.size, 1)) * 100));
    setStage("uploading");

    for (let i = 0; i < totalChunks; i++) {
      if (abortRef.current) return;
      if (have.has(i)) continue;
      const start = i * CHUNK, end = Math.min(start + CHUNK, file.size);
      let lastErr = null;
      for (let attempt = 0; attempt < 5; attempt++) {
        if (abortRef.current) return;
        if (attempt) await sleep(1000 * 2 ** (attempt - 1));     // 1, 2, 4, 8 s
        const fd = new FormData();
        fd.append("upload_id", uploadId);
        fd.append("chunk_index", String(i));
        fd.append("total_chunks", String(totalChunks));
        fd.append("filename", file.name);
        fd.append("file_size", String(file.size));
        fd.append("chunk", file.slice(start, end), file.name);
        try {
          const res = await fetch("/parquet/chunk", { method: "POST", body: fd });
          if (res.ok) { lastErr = null; break; }
          const e = await res.json().catch(() => ({}));
          lastErr = new Error(e.error || `Server answered ${res.status}`);
          if (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429) break;  // won't fix itself
        } catch (e) { lastErr = new Error("Network problem — " + e.message); }
      }
      if (lastErr) {
        setStage("upload");
        setError(`Upload stopped at ${Math.round((bytesSent / file.size) * 100)}%: ${lastErr.message}. `
          + "Select the same file again to continue from where it stopped.");
        return;
      }
      bytesSent += (end - start);
      setUploadedBytes(bytesSent);
      setUploadProgress(Math.round((bytesSent / file.size) * 100));
    }

    setStage("server-processing");
    setForgeStep(""); setForgeProgress(0); setForgeStartedAt(Date.now());
    const t0 = Date.now();
    try {
      const fd = new FormData();
      fd.append("upload_id", uploadId);
      let res = await fetch("/parquet/convert", { method: "POST", body: fd });
      if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || `Server error ${res.status}`); }
      delete resume[fp]; saveResume(resume);                  // fully uploaded — nothing left to resume

      // Streamed on the server in the background — poll, then show/download the result(s)
      if (res.status === 202) {
        const { job } = await res.json();
        let misses = 0, st;
        for (;;) {
          if (abortRef.current) return;
          await sleep(1500);
          try {
            const sr = await fetch(`/parquet/status/${job}`, { cache: "no-store" });
            st = await sr.json();
            if (!sr.ok) throw new Error(st.error || `Status ${sr.status}`);
            misses = 0;
          } catch (e) {
            if (++misses >= 20) throw new Error("Lost contact with the server while converting (" + e.message + ")");
            continue;
          }
          setForgeStep(st.step || ""); setForgeProgress(st.progress || 0);
          if (st.state === "error" || st.state === "cancelled") throw new Error(st.error || "Conversion failed");
          if (st.state === "done") break;
        }
        const outs = (st.outputs || []).map((o, i) => ({ ...o, url: `/parquet/result/${job}?file=${i}` }));
        const totalSize = outs.reduce((a, o) => a + (o.size || 0), 0);
        const duration = Date.now() - t0;
        setJobOutputs(outs);
        setJobInfo({ rows: st.rows, cols: st.cols, padded: st.padded || 0, joined: st.joined || 0,
          joined_cols: st.joined_cols || {}, skipped: st.skipped || [], seconds: st.seconds });
        const entry = { id: uploadId, filename: outs.length === 1 ? outs[0].name : `${baseName} (${outs.length} files)`, originalName: file.name, date: new Date().toISOString(), rows: st.rows, originalSize: file.size, parquetSize: totalSize, method: "server", duration };
        if (userEmail) { saveHistory(userEmail, entry); setHistory(loadHistory(userEmail)); }
        setForgeDuration(duration);
        if (outs.length === 1 && outs[0].size <= BLOB_MAX) {
          // small enough to keep in the tab → Viewer / Validate work on it
          setForgeStep("Downloading Parquet"); setForgeProgress(100);
          const r2 = await fetch(outs[0].url);
          if (!r2.ok) { const e = await r2.json().catch(() => ({})); throw new Error(e.error || `Download failed ${r2.status}`); }
          const blob = await r2.blob();
          setCurrentFile(prev => ({ ...prev, name: outs[0].name }));
          setResult({ url: URL.createObjectURL(blob), beforeSize: file.size, afterSize: blob.size, rowCount: st.rows, isValid: true, serverMode: true });
        } else {
          setCurrentFile(prev => ({ ...prev, name: outs.length === 1 ? outs[0].name : `${baseName} (${outs.length} files)` }));
          setResult({ directUrl: outs.length === 1 ? outs[0].url : null, beforeSize: file.size, afterSize: totalSize, rowCount: st.rows, isValid: true, serverMode: true, isJobMulti: outs.length > 1 });
        }
        setStage("success");
        return;
      }

      jobRef.current = null;                    // in-memory path: the server already removed the upload
      const contentType = res.headers.get("Content-Type") || "";
      const duration = Date.now() - t0;

      if (contentType.includes("json")) {
        // Multi-sheet response — individual parquet per sheet
        const json = await res.json();
        if (json.multi_sheet && json.sheets?.length) {
          const sheets = json.sheets.map(s => {
            const bytes = Uint8Array.from(atob(s.data_b64), c => c.charCodeAt(0));
            const blob = new Blob([bytes], { type: "application/octet-stream" });
            return { name: s.name, filename: s.filename, url: URL.createObjectURL(blob), rows: s.rows, cols: s.cols, size: s.size };
          });
          const totalSize = sheets.reduce((a, s) => a + s.size, 0);
          // Auto-trigger downloads for all sheets
          sheets.forEach((s, i) => {
            setTimeout(() => {
              const a = document.createElement("a"); a.href = s.url; a.download = s.filename;
              document.body.appendChild(a); a.click(); document.body.removeChild(a);
            }, i * 400);
          });
          const entry = { id: uploadId, filename: `${baseName} (${sheets.length} sheets)`, originalName: file.name, date: new Date().toISOString(), originalSize: file.size, parquetSize: totalSize, method: "server", duration };
          if (userEmail) { saveHistory(userEmail, entry); setHistory(loadHistory(userEmail)); }
          setMultiSheets(sheets);
          setCurrentFile(prev => ({ ...prev, name: `${baseName} (${sheets.length} sheets)` }));
          setResult({ beforeSize: file.size, afterSize: totalSize, isValid: true, serverMode: true, isMultiSheet: true });
          setForgeDuration(duration);
          setStage("success");
          return;
        }
      }

      // Single parquet binary response
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const outName = baseName + ".parquet";
      setCurrentFile(prev => ({ ...prev, name: outName }));
      const entry = { id: uploadId, filename: outName, originalName: file.name, date: new Date().toISOString(), originalSize: file.size, parquetSize: blob.size, method: "server", duration };
      if (userEmail) { saveHistory(userEmail, entry); setHistory(loadHistory(userEmail)); }
      setResult({ url, beforeSize: file.size, afterSize: blob.size, rowCount: null, isValid: true, serverMode: true });
      setForgeDuration(duration);
      setStage("success");
    } catch (e) {
      if (abortRef.current) return;
      setStage("upload");
      setError("Server conversion failed: " + e.message);
    }
  }

  // Cancel button (upload or server conversion): stop polling and tell the server to stop + clean up
  function cancelServerJob() {
    abortRef.current = true;
    const id = jobRef.current;
    if (id && stage === "server-processing") fetch(`/parquet/cleanup/${id}`, { method: "POST" }).catch(() => { });
    setStage("upload");
  }

  async function saveToMyFiles(which = "all") {
    const id = jobRef.current;
    if (!id) return;
    const single = which === "all" && jobOutputs?.length === 1 ? 0 : which;
    if (savedIdsRef.current[single]?.length) {             // already put in My Files by "Analyse in Chat"
      setSaveState(s => ({ ...s, [which]: "saved" }));
      return savedIdsRef.current[single];
    }
    setSaveState(s => ({ ...s, [which]: "saving" }));
    try {
      const r = await fetch(`/parquet/save/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: which }) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || `Server answered ${r.status}`);
      savedIdsRef.current[which] = (j.saved || []).map(f => f.id);
      if (which === "all" && (j.saved || []).length === 1) savedIdsRef.current[0] = [j.saved[0].id];
      setSaveState(s => ({ ...s, [which]: "saved" }));
      return savedIdsRef.current[which];
    } catch (e) {
      setSaveState(s => ({ ...s, [which]: e.message }));
      throw e;
    }
  }

  // Analysis button: put the Parquet in My Files (once) and return its id, so the page can open
  // My Files chat with that file already selected. which = output index | "sheet<i>" | undefined.
  async function analyseInChat(which) {
    const key = which === undefined ? (jobOutputs?.length === 1 ? 0 : "blob") : which;
    if (savedIdsRef.current[key]?.length) return savedIdsRef.current[key][0];
    setSaveState(s => ({ ...s, ["an_" + key]: "saving" }));
    try {
      let id;
      if (jobRef.current && typeof key === "number" && jobOutputs?.[key]) {
        id = (await saveToMyFiles(key))[0];
        if (jobOutputs.length === 1) setSaveState(s => ({ ...s, all: "saved" }));
      } else {
        // converted in the in-memory path → upload the Parquet bytes we already hold
        const sheetIdx = typeof key === "string" && key.startsWith("sheet") ? Number(key.slice(5)) : null;
        const src = sheetIdx !== null ? multiSheets?.[sheetIdx] : { url: result?.url, filename: currentFile?.name };
        if (!src?.url) throw new Error("The converted file is no longer in this tab. Convert it again.");
        const blob = await (await fetch(src.url)).blob();
        const fd = new FormData();
        fd.append("file", new File([blob], src.filename || "data.parquet", { type: "application/octet-stream" }));
        const r = await fetch("/api/filehub/upload", { method: "POST", credentials: "include", body: fd });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || `Upload failed (${r.status})`);
        id = j.file?.id || j.id || j.entry?.id;
        if (!id) throw new Error("My Files did not return the new file id");
        savedIdsRef.current[key] = [id];
      }
      setSaveState(s => ({ ...s, ["an_" + key]: "saved" }));
      return id;
    } catch (e) {
      setSaveState(s => ({ ...s, ["an_" + key]: e.message }));
      throw e;
    }
  }

  // ── Handle file ────────────────────────────────────────────────────────────
  const handleFile = useCallback((file) => {
    setError(null);
    // Every file goes to the server converter. The old in-browser path (SheetJS) changed data:
    // 000123 → 123, 19-digit IDs rounded, 01/04/2025 read as 4 January, only the first sheet kept.
    uploadToServer(file); return;
    const parsedName = file.name.replace(/\.[^/.]+$/, "") + ".parquet";
    setCurrentFile({ name: parsedName, size: file.size, originalName: file.name, parseMs: 0 });
    startLoadTimer(file.name);
    const t0 = Date.now();
    const reader = new FileReader();
    reader.onload = (e) => {
      try {
        const wb = XLSX.read(new Uint8Array(e.target.result), { type: "array", cellDates: true });
        processData(XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { defval: "" }), { parseMs: Date.now() - t0 });
      } catch (err) { stopLoadTimer(); setStage("upload"); setError("This file could not be read: " + err.message); }
    };
    reader.readAsArrayBuffer(file);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userEmail]);

  function handleFileInputChange(e) { if (e.target.files?.length) handleFile(e.target.files[0]); e.target.value = ""; }
  function handleDrop(e) { e.preventDefault(); setDragover(false); if (e.dataTransfer.files?.length) handleFile(e.dataTransfer.files[0]); }

  function handleRawInput(fmt) {
    const txt = pasteText.trim(); if (!txt) return;
    startLoadTimer(fmt === "json" ? "pasted JSON" : "pasted CSV");
    const t0 = Date.now();
    try {
      let json;
      if (fmt === "json") { json = JSON.parse(txt); if (!Array.isArray(json)) json = [json]; }
      else if (txt.includes("\n")) {
        stopLoadTimer(); setShowPaste?.(false);
        uploadToServer(new File([txt + "\n"], "pasted_data.csv", { type: "text/csv", lastModified: Date.now() }));
        return;
      }
      else { const wb = XLSX.read(txt, { type: "string" }); json = XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { defval: "" }); }
      setCurrentFile({ name: "pasted_data.parquet", size: txt.length, originalName: "Raw Paste", parseMs: 0 });
      processData(json, { parseMs: Date.now() - t0 });
    } catch (e) { stopLoadTimer(); setStage("upload"); setError("Parsing failed: " + e.message); }
  }

  function loadDemoData() {
    startLoadTimer("demo_dataset");
    const t0 = Date.now();
    const demo = Array.from({ length: 200 }, (_, i) => ({
      index: i + 1,
      uuid: crypto.randomUUID?.() || Math.random().toString(36).substring(2),
      timestamp: new Date().toISOString(),
      category: ["Infrastructure", "Deployment", "Maintenance", "Security"][i % 4],
      load_factor: +((Math.random() * 100).toFixed(2)),
      is_active: Math.random() > 0.3,
    }));
    setCurrentFile({ name: "demo_dataset.parquet", size: JSON.stringify(demo).length, originalName: "Demo Data", parseMs: 0 });
    processData(demo, { parseMs: Date.now() - t0 });
  }

  // ── Schema ─────────────────────────────────────────────────────────────────
  function updateSchemaName(i, name) { setSchema(s => s.map((c, idx) => idx === i ? { ...c, name } : c)); }
  function updateSchemaType(i, type) { setSchema(s => s.map((c, idx) => idx === i ? { ...c, type } : c)); }

  // ── Forge (DuckDB browser) ─────────────────────────────────────────────────
  async function forgeParquet() {
    if (!dbReady || !dbRef.current) { setError("The browser engine is still loading. Try again in a few seconds."); return; }
    const t0 = Date.now();
    setForgeProgress(0); setForgeStep("Preparing…"); setForgeDuration(null); setStage("forging");
    try {
      const db = dbRef.current;
      setForgeProgress(5); setForgeStep("Serialising rows to TSV…");
      const headers = schema.map(s => s.name);
      const tsvRows = [headers.join("\t")];
      const total = data.length;
      for (let i = 0; i < total; i++) {
        tsvRows.push(schema.map(s => String(data[i][s.orig] ?? "").replace(/[\n\r\t]/g, " ")).join("\t"));
        if (i % 5000 === 0 && i > 0) { setForgeProgress(5 + Math.round((i / total) * 25)); await new Promise(r => setTimeout(r, 0)); }
      }
      const tsvName = `input_${Date.now()}.tsv`;
      const parquetName = `output_${Date.now()}.parquet`;
      setForgeProgress(30); setForgeStep("Registering with DuckDB…");
      const conn = await db.connect();
      await db.registerFileText(tsvName, tsvRows.join("\n") + "\n");
      setForgeProgress(50); setForgeStep("Converting to Parquet…");
      await conn.query(`COPY (SELECT * FROM read_csv_auto('${tsvName}', delim='\t', header=True)) TO '${parquetName}' (FORMAT PARQUET)`);
      setForgeProgress(80); setForgeStep("Validating…");
      const vr = await conn.query(`SELECT COUNT(*) as count FROM '${parquetName}'`);
      const parquetRowCount = Number(vr.toArray()[0].count);
      setForgeProgress(90); setForgeStep("Reading buffer…");
      const buf = await db.copyFileToBuffer(parquetName);
      setForgeProgress(100); setForgeStep("Done!");
      const blob = new Blob([buf], { type: "application/octet-stream" });
      const url = URL.createObjectURL(blob);
      const duration = Date.now() - t0;
      setForgeDuration(duration);
      const entry = { id: Date.now().toString(36), filename: currentFile.name, originalName: currentFile.originalName, date: new Date().toISOString(), rows: parquetRowCount, originalSize: currentFile.size, parquetSize: buf.length, method: "browser", duration };
      if (userEmail) { saveHistory(userEmail, entry); setHistory(loadHistory(userEmail)); }
      setResult({ url, isValid: parquetRowCount === data.length, beforeSize: currentFile.size || 1, afterSize: buf.length, rowCount: parquetRowCount, sourceRowCount: data.length, serverMode: false });
      await conn.close();
      setTimeout(() => setStage("success"), 400);
    } catch (e) {
      console.error(e); setStage("editor"); setForgeProgress(0);
      setError("Conversion failed: " + e.message);
    }
  }

  // ── Viewer ─────────────────────────────────────────────────────────────────
  async function openViewer() {
    if (!result?.url) return;
    if (!dbReady || !dbRef.current) { setError("The browser engine is still loading. Try again in a few seconds."); return; }
    setViewCols([]); setViewRows([]); setViewTotal(0);
    setViewPage(0); setViewSort({ col: null, dir: "ASC" }); setViewSearch("");
    viewColsRef.current = [];
    setViewLoading(true);
    setStage("viewer");
    try {
      const res = await fetch(result.url);
      const buf = await res.arrayBuffer();
      await dbRef.current.registerFileBuffer(VIEWER_FILE, new Uint8Array(buf));
      await runViewQuery(0, { col: null, dir: "ASC" }, "");
    } catch (e) {
      console.error(e); setStage("success"); setError("Could not open the viewer: " + e.message);
    } finally {
      setViewLoading(false);
    }
  }

  async function runViewQuery(page, sort, search) {
    if (!dbRef.current) return;
    setViewLoading(true);
    try {
      const conn = await dbRef.current.connect();
      if (viewColsRef.current.length === 0) {
        const desc = await conn.query(`DESCRIBE SELECT * FROM '${VIEWER_FILE}' LIMIT 0`);
        viewColsRef.current = desc.toArray().map(r => String(r.column_name));
        setViewCols(viewColsRef.current);
      }
      const cols = viewColsRef.current;
      const safe = search.replace(/'/g, "''");
      const where = search
        ? `WHERE ${cols.map(c => `TRY_CAST("${c.replace(/"/g, '""')}" AS VARCHAR) ILIKE '%${safe}%'`).join(" OR ")}`
        : "";
      const order = sort.col ? `ORDER BY "${sort.col.replace(/"/g, '""')}" ${sort.dir}` : "";
      const total = Number((await conn.query(`SELECT COUNT(*) as n FROM '${VIEWER_FILE}' ${where}`)).toArray()[0].n);
      setViewTotal(total);
      const rows = (await conn.query(`SELECT * FROM '${VIEWER_FILE}' ${where} ${order} LIMIT ${VIEW_PAGE_SIZE} OFFSET ${page * VIEW_PAGE_SIZE}`))
        .toArray().map(r => { const o = {}; cols.forEach(c => { o[c] = r[c] === null || r[c] === undefined ? "" : String(r[c]); }); return o; });
      setViewRows(rows);
      setViewPage(page);
      await conn.close();
    } catch (e) {
      console.error("View query failed:", e);
    } finally {
      setViewLoading(false);
    }
  }

  function handleViewSort(col) {
    const newSort = viewSort.col === col
      ? { col, dir: viewSort.dir === "ASC" ? "DESC" : "ASC" }
      : { col, dir: "ASC" };
    setViewSort(newSort);
    runViewQuery(0, newSort, viewSearch);
  }

  function handleViewPage(newPage) { runViewQuery(newPage, viewSort, viewSearch); }

  function closeViewer() {
    setStage("success");
    setViewCols([]); setViewRows([]); viewColsRef.current = [];
  }

  // ── Validation ─────────────────────────────────────────────────────────────
  async function openValidation() {
    if (!result?.url) return;
    if (!dbReady || !dbRef.current) { setError("The browser engine is still loading. Try again in a few seconds."); return; }
    setValidationData(null);
    setStage("validating");
    try {
      const db = dbRef.current;
      // Register file if not already loaded (viewer may have done it already)
      const res = await fetch(result.url);
      const buf = await res.arrayBuffer();
      await db.registerFileBuffer(VIEWER_FILE, new Uint8Array(buf));

      const conn = await db.connect();

      // Total row count
      const countRes = await conn.query(`SELECT COUNT(*) as n FROM '${VIEWER_FILE}'`);
      const totalRows = Number(countRes.toArray()[0].n);

      // DuckDB SUMMARIZE — returns column_name, column_type, min, max, approx_unique, null_percentage, count, std
      const sumRes = await conn.query(`SUMMARIZE SELECT * FROM '${VIEWER_FILE}'`);
      const cols = sumRes.toArray().map(r => {
        const nullPct = r.null_percentage != null ? Number(r.null_percentage) : 0;
        const nullCount = Math.round((nullPct / 100) * totalRows);
        return {
          name:     String(r.column_name),
          type:     String(r.column_type),
          min:      r.min != null ? String(r.min) : null,
          max:      r.max != null ? String(r.max) : null,
          unique:   r.approx_unique != null ? Number(r.approx_unique) : null,
          nullPct:  +nullPct.toFixed(1),
          nullCount,
          nonNull:  totalRows - nullCount,
          std:      r.std != null ? (+Number(r.std).toFixed(3)) : null,
        };
      });

      await conn.close();

      // Build check results
      const checks = [
        { label: "File is valid Parquet",     pass: true,                              detail: `${formatSizeLocal(result.afterSize)} · snappy compression` },
        { label: "Rows converted",            pass: totalRows > 0,                    detail: `${totalRows.toLocaleString()} row${totalRows !== 1 ? "s" : ""}${result.rowCount ? ` (source: ${result.rowCount.toLocaleString()})` : ""}` },
        { label: "Columns preserved",         pass: cols.length > 0,                  detail: `${cols.length} column${cols.length !== 1 ? "s" : ""}` },
        { label: "No fully-empty columns",    pass: cols.every(c => c.nonNull > 0),   detail: cols.some(c => c.nonNull === 0) ? cols.filter(c => c.nonNull === 0).map(c => c.name).join(", ") + " — all nulls" : "All columns have data" },
        { label: "Row count matches source",  pass: !result.rowCount || totalRows === result.rowCount, detail: result.rowCount ? (totalRows === result.rowCount ? "Exact match" : `Mismatch: Parquet has ${totalRows}, source had ${result.rowCount}`) : "Source count unavailable (server mode)" },
      ];

      setValidationData({ totalRows, cols, checks, sourceRows: result.rowCount || null });
      setStage("validation");
    } catch (e) {
      console.error(e);
      setStage("success");
      setError("Validation failed: " + e.message);
    }
  }

  // ── Misc ───────────────────────────────────────────────────────────────────
  function downloadResult() {
    if (!result || !(result.url || result.directUrl)) return;
    const a = document.createElement("a"); a.href = result.url || result.directUrl; a.download = currentFile.name;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
  }

  function resetAll() {
    if (jobRef.current) { fetch(`/parquet/cleanup/${jobRef.current}`, { method: "POST" }).catch(() => { }); jobRef.current = null; }
    setJobOutputs(null); setJobInfo(null); setSaveState({}); savedIdsRef.current = {}; setError(null); setResumeNote("");
    setStage("upload"); setData([]); setSchema([]); setResult(null); setMultiSheets(null);
    setSearch(""); setShowPaste(false); setPasteText("");
    setForgeProgress(0); setForgeStep(""); setForgeDuration(null);
    stopLoadTimer(); setLoadElapsed(0); setLoadingFileName("");
    setUploadProgress(0); setUploadedBytes(0); setTotalUploadBytes(0);
    setViewCols([]); setViewRows([]); viewColsRef.current = [];
    abortRef.current = false;
  }

  function handleClearHistory() {
    if (!userEmail || !confirm("Clear your conversion history?")) return;
    clearHistoryEntries(userEmail); setHistory([]); setShowHistory(false);
  }

  const filteredRows = search
    ? data.filter(r => Object.values(r).some(v => String(v).toLowerCase().includes(search.toLowerCase())))
    : data;
  const reduction = result && result.beforeSize > 0 ? (((result.beforeSize - result.afterSize) / result.beforeSize) * 100).toFixed(1) : 0;
  const viewTotalPages = Math.ceil(viewTotal / VIEW_PAGE_SIZE);

  const value = {
    userEmail, ensureEngine,
    stage, setStage, dbReady, dbError, dragover, setDragover, showPaste, setShowPaste,
    pasteText, setPasteText, search, setSearch,
    loadingFileName, loadElapsed,
    uploadProgress, uploadedBytes, totalUploadBytes, abortRef,
    forgeProgress, forgeStep, forgeDuration, forgeStartedAt,
    error, setError, limits, resumeNote,
    jobOutputs, jobInfo, saveState, saveToMyFiles, analyseInChat, cancelServerJob,
    data, schema, currentFile, result, multiSheets,
    history, showHistory, setShowHistory,
    viewCols, viewRows, viewTotal, viewPage, viewSort, setViewSort, viewSearch, setViewSearch, viewLoading,
    validationData,
    fileInputRef,
    handleFileInputChange, handleDrop, handleRawInput, loadDemoData,
    updateSchemaName, updateSchemaType,
    forgeParquet, openViewer, runViewQuery, handleViewSort, handleViewPage, closeViewer,
    openValidation, downloadResult, resetAll, handleClearHistory,
    filteredRows, reduction, viewTotalPages,
  };

  return <ParquetConverterContext.Provider value={value}>{children}</ParquetConverterContext.Provider>;
}

function formatSizeLocal(bytes) {
  if (!bytes) return "0 B";
  const k = 1024, s = ["B", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + " " + s[i];
}
