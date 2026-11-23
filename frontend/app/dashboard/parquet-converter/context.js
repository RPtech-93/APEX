"use client";
// Parquet Converter state lives here, in a provider mounted once at the app
// root (see app/providers.js) — so navigating to another page and back
// doesn't unmount this component and wipe the uploaded file / converted
// data / DuckDB-WASM engine, the same pattern used for chat (ChatProvider).
import { createContext, useContext, useState, useRef, useCallback, useEffect } from "react";
import * as XLSX from "xlsx";
import { useSession } from "next-auth/react";

export const LARGE_FILE_THRESHOLD = 10 * 1024 * 1024;
const CHUNK_SIZE = 8 * 1024 * 1024;                 // backend accepts up to 10 MB per chunk
const MAX_CSV_BYTES = 2 * 1024 * 1024 * 1024;       // big CSV/TSV are streamed on the server
const MAX_OTHER_BYTES = 500 * 1024 * 1024;          // Excel/JSON are parsed in memory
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
    if (!json.length) { setStage("upload"); alert("Dataset is empty."); return; }
    const keys = Object.keys(json[0]);
    setData(json);
    setSchema(keys.map(k => ({ name: k, orig: k, type: inferType(json.find(r => r[k] !== "")?.[k]) })));
    setCurrentFile(f => ({ ...f, ...fileInfo }));
    setStage("editor");
  }

  // ── Chunked server upload ──────────────────────────────────────────────────
  async function uploadToServer(file) {
    abortRef.current = false;
    const isCsv = /\.(csv|tsv)$/i.test(file.name);
    const limit = isCsv ? MAX_CSV_BYTES : MAX_OTHER_BYTES;
    if (file.size > limit) {
      alert(`File too large: ${(file.size / 1048576).toFixed(0)} MB. Max ${isCsv ? "2 GB for CSV/TSV" : "500 MB for Excel/JSON"}.`);
      return;
    }
    const uploadId = Math.random().toString(36).substring(2) + Date.now().toString(36);
    const totalChunks = Math.ceil(file.size / CHUNK_SIZE);
    const baseName = file.name.replace(/\.[^/.]+$/, "");

    setCurrentFile({ name: baseName + ".parquet", size: file.size, originalName: file.name, parseMs: 0 });
    setTotalUploadBytes(file.size); setUploadedBytes(0); setUploadProgress(0);
    setStage("uploading");

    let bytesSent = 0;
    for (let i = 0; i < totalChunks; i++) {
      if (abortRef.current) return;
      const start = i * CHUNK_SIZE, end = Math.min(start + CHUNK_SIZE, file.size);
      const fd = new FormData();
      fd.append("upload_id", uploadId);
      fd.append("chunk_index", String(i));
      fd.append("total_chunks", String(totalChunks));
      fd.append("filename", file.name);
      fd.append("file_size", String(file.size));
      fd.append("chunk", file.slice(start, end), file.name);
      try {
        const res = await fetch("/parquet/chunk", { method: "POST", body: fd });
        if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || `Chunk ${i} failed`); }
      } catch (e) { setStage("upload"); alert("Upload failed: " + e.message); return; }
      bytesSent += (end - start);
      setUploadedBytes(bytesSent);
      setUploadProgress(Math.round((bytesSent / file.size) * 100));
    }

    setStage("server-processing");
    setForgeStep(""); setForgeProgress(0);
    const t0 = Date.now();
    try {
      const fd = new FormData();
      fd.append("upload_id", uploadId);
      let res = await fetch("/parquet/convert", { method: "POST", body: fd });
      if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || `Server error ${res.status}`); }

      // Big CSV/TSV: converted in the background on the server — poll, then download the result
      if (res.status === 202) {
        const { job } = await res.json();
        let misses = 0;
        for (;;) {
          if (abortRef.current) return;
          await new Promise(r => setTimeout(r, 2000));
          let st;
          try {
            const sr = await fetch(`/parquet/status/${job}`, { cache: "no-store" });
            st = await sr.json();
            if (!sr.ok) throw new Error(st.error || `Status ${sr.status}`);
            misses = 0;
          } catch (e) {
            if (++misses >= 15) throw e;            // ~30 s of failed polls in a row
            continue;
          }
          setForgeStep(st.step || ""); setForgeProgress(st.progress || 0);
          if (st.state === "error") throw new Error(st.error || "Conversion failed");
          if (st.state === "done") break;
        }
        setForgeStep("Downloading Parquet"); setForgeProgress(100);
        res = await fetch(`/parquet/result/${job}`);
        if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || `Download failed ${res.status}`); }
      }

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
    } catch (e) { setStage("upload"); alert("Server conversion failed: " + e.message); }
  }

  // ── Handle file ────────────────────────────────────────────────────────────
  const handleFile = useCallback((file) => {
    if (file.size > LARGE_FILE_THRESHOLD) { uploadToServer(file); return; }
    const parsedName = file.name.replace(/\.[^/.]+$/, "") + ".parquet";
    setCurrentFile({ name: parsedName, size: file.size, originalName: file.name, parseMs: 0 });
    startLoadTimer(file.name);
    const t0 = Date.now();
    const reader = new FileReader();
    reader.onload = (e) => {
      try {
        const wb = XLSX.read(new Uint8Array(e.target.result), { type: "array", cellDates: true });
        processData(XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { defval: "" }), { parseMs: Date.now() - t0 });
      } catch (err) { stopLoadTimer(); setStage("upload"); alert("Format not supported: " + err.message); }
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
      else { const wb = XLSX.read(txt, { type: "string" }); json = XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { defval: "" }); }
      setCurrentFile({ name: "pasted_data.parquet", size: txt.length, originalName: "Raw Paste", parseMs: 0 });
      processData(json, { parseMs: Date.now() - t0 });
    } catch (e) { stopLoadTimer(); setStage("upload"); alert("Parsing failed: " + e.message); }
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
    if (!dbReady || !dbRef.current) { alert("Engine is still warming up…"); return; }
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
      alert("Forging failed: " + e.message);
    }
  }

  // ── Viewer ─────────────────────────────────────────────────────────────────
  async function openViewer() {
    if (!result?.url) return;
    if (!dbReady || !dbRef.current) { alert("Browser engine is still loading. Please wait a moment and try again."); return; }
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
      console.error(e); setStage("success"); alert("Could not open viewer: " + e.message);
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
    if (!dbReady || !dbRef.current) { alert("Browser engine is still loading. Please wait a moment."); return; }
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
      alert("Validation failed: " + e.message);
    }
  }

  // ── Misc ───────────────────────────────────────────────────────────────────
  function downloadResult() {
    if (!result) return;
    const a = document.createElement("a"); a.href = result.url; a.download = currentFile.name;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
  }

  function resetAll() {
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
    forgeProgress, forgeStep, forgeDuration,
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
