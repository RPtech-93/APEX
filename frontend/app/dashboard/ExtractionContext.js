"use client";
import { createContext, useContext, useState, useRef } from "react";

const PDFExtractorContext = createContext(null);

// Invoice template Excel: one sheet per vendor/brand, not one per PDF.
// "NVIDIASingaporePTE,Ltd." / "NVIDIA Singapore Pte. Ltd." / "NVIDIA Corporation" -> one NVIDIA sheet.
const LEGAL_SUFFIX = /(PRIVATELIMITED|PVTLTD|PTELTD|PTYLTD|LIMITED|LTD|PVT|PTE|PTY|INC|INCORPORATED|LLC|LLP|CORPORATION|CORP|COMPANY|CO|GMBH|SA|AG|BV)$/;

function vendorKey(name) {
  let k = String(name || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  for (let prev = ""; prev !== k; ) { prev = k; k = k.replace(LEGAL_SUFFIX, ""); }
  return k;
}

function groupInvoiceRowsByVendor(rows) {
  const groups = [];          // [{ key, names: {original: count}, rows }] in first-seen order
  rows.forEach(r => {
    const name = String(r.vendor_name || "").trim();
    const key = vendorKey(name) || `FILE:${r._source || "Data"}`;   // no vendor read -> keep per file
    let g = groups.find(x => x.key === key ||
      (!key.startsWith("FILE:") && !x.key.startsWith("FILE:") && Math.min(key.length, x.key.length) >= 4 &&
       (key.startsWith(x.key) || x.key.startsWith(key))));
    if (!g) { g = { key, names: {}, rows: [] }; groups.push(g); }
    if (g.key.length > key.length) g.key = key;                  // keep the shortest (brand-level) key
    const label = name || r._source || "Data";
    g.names[label] = (g.names[label] || 0) + 1;
    g.rows.push(r);
  });
  const out = {};
  groups.forEach(g => {
    const label = Object.entries(g.names).sort((a, b) => b[1] - a[1])[0][0];
    let title = label, n = 2;
    while (out[title]) title = `${label} (${n++})`;
    // Same invoice's lines stay together, invoices in number order; line order kept (stable sort).
    out[title] = g.rows.slice().sort((a, b) =>
      String(a.invoice_no || "").localeCompare(String(b.invoice_no || ""), undefined, { numeric: true }));
  });
  return out;
}

export function ExtractionProvider({ children }) {
  // ── Files ──────────────────────────────────────────────────────────────────
  const [files, setFiles] = useState([]);

  // ── Schema ─────────────────────────────────────────────────────────────────
  const [activeTemplate, setActiveTemplate] = useState(null);
  const [docFields, setDocFields] = useState([]);
  const [rowFields, setRowFields] = useState([]);
  const [hasRows, setHasRows] = useState(true);
  const [rowLabel, setRowLabel] = useState("Rows");
  const [userRequest, setUserRequest] = useState("");
  const [nlText, setNlText] = useState("");

  // ── Loading flags ──────────────────────────────────────────────────────────
  const [nlLoading, setNlLoading] = useState(false);
  const [suggestLoading, setSuggestLoading] = useState(false);

  // ── Extraction state ────────────────────────────────────────────────────────
  const [phase, setPhase] = useState("idle"); // idle | previewing | extracting | done
  const [progress, setProgress] = useState(0);
  const [progressLabel, setProgressLabel] = useState("");
  const [previewRows, setPreviewRows] = useState([]);
  const [rows, setRows] = useState([]);
  const [error, setError] = useState("");
  // Backend checks (rows-vs-total mismatch, fields not found) — per file.
  const [warnings, setWarnings] = useState([]);
  // Insurance Financials: the Credit Agent workbook returned by /extract-financial
  const [financialXlsx, setFinancialXlsx] = useState(null);

  // ── Per-file elapsed timer — a live-ticking counter (not just a static
  // "Processing…" label) so a genuinely slow scanned/OCR file still LOOKS
  // alive instead of looking identical to a hung/stuck request. ──────────────
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const timerRef = useRef(null);
  function startFileTimer() {
    stopFileTimer();
    setElapsedSeconds(0);
    timerRef.current = setInterval(() => setElapsedSeconds(s => s + 1), 1000);
  }
  function stopFileTimer() {
    if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null; }
  }
  function statusHint(seconds) {
    if (seconds < 15) return "";
    if (seconds < 60) return "Still working — reading the document(s)…";
    if (seconds < 180) return "Still working — if any file is a scanned document, it needs OCR first, which takes longer than a normal PDF.";
    return "Still working — large/scanned documents can take up to ~15 minutes each. This is not stuck, just slow on this hardware.";
  }

  // ── Actions ────────────────────────────────────────────────────────────────
  function applyTemplate(t) {
    setActiveTemplate(t.id);
    setDocFields([...t.doc_fields]);
    setRowFields([...t.row_fields]);
    setHasRows(t.has_rows);
    setRowLabel(t.row_label || "Rows");
    setUserRequest(t.user_request || "");
    setNlText("");
    setPreviewRows([]); setRows([]); setError(""); setPhase("idle");
  }

  async function handleNLParse() {
    if (!nlText.trim()) return;
    setNlLoading(true); setError("");
    try {
      const res = await fetch("/pdf-extractor/parse-nl-fields", {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: nlText }),
      });
      const data = await res.json();
      if (data.error) throw new Error(data.error);
      setDocFields(data.doc_fields || []);
      setRowFields(data.row_fields || []);
      setHasRows(data.has_rows ?? true);
      setRowLabel(data.row_label || "Rows");
      setUserRequest(nlText);
      setActiveTemplate("custom");
      setPreviewRows([]); setRows([]); setPhase("idle");
    } catch (e) { setError(`Could not parse request: ${e.message}`); }
    setNlLoading(false);
  }

  async function handleAISuggest() {
    if (!files.length) { setError("Upload at least one PDF first."); return; }
    setSuggestLoading(true); setError("");
    const fd = new FormData(); fd.append("pdf", files[0]);
    try {
      const res = await fetch("/pdf-extractor/suggest-fields", {
        method: "POST", credentials: "include", body: fd,
      });
      const data = await res.json();
      if (data.error) throw new Error(data.error);
      setDocFields(data.doc_fields || []);
      setRowFields(data.row_fields || []);
      setHasRows(data.has_rows ?? true);
      setRowLabel(data.row_label || "Rows");
      setUserRequest(`Extract all data from this ${data.doc_type || "document"}`);
      setActiveTemplate("custom");
      setPreviewRows([]); setRows([]); setPhase("idle");
    } catch (e) { setError(`AI suggest failed: ${e.message}`); }
    setSuggestLoading(false);
  }

  async function runExtraction(previewOnly = false) {
    // A page refresh resets all of this context's state (files, template
    // selection) back to empty, since nothing here is persisted -- without
    // this check, clicking Extract afterwards silently did nothing at all,
    // which looked exactly like the app being stuck/broken.
    if (!files.length) { setError("No file selected — please upload a PDF first (a page refresh clears the previous selection)."); return; }
    if (!docFields.length && !rowFields.length) { setError("No template/fields selected — please choose a template or describe what to extract."); return; }
    setError("");
    // Snapshot everything at call-time so the async loop is independent of re-renders
    const snapFiles = [...files];
    const schema = { doc_fields: docFields, row_fields: rowFields, has_rows: hasRows, row_label: rowLabel, user_request: userRequest, template: activeTemplate };

    // Insurance Financials runs the Credit Agent engine on ALL files in one request
    // (one company's years can come from several PDFs). Preview = the same run on file 1.
    if (activeTemplate === "insurance_financial") {
      const runFiles = previewOnly ? snapFiles.slice(0, 1) : snapFiles;
      setPhase(previewOnly ? "previewing" : "extracting"); setProgress(5); setRows([]); setWarnings([]); setFinancialXlsx(null);
      setProgressLabel(`Reading ${runFiles.length} file${runFiles.length !== 1 ? "s" : ""} with the Credit Agent engine…`);
      startFileTimer();
      const fd = new FormData();
      runFiles.forEach(f => fd.append("pdf", f));
      try {
        const res = await fetch("/pdf-extractor/extract-financial", { method: "POST", credentials: "include", body: fd });
        const data = await res.json();
        if (data.error) throw new Error(data.error);
        const out = data.rows || [];
        if (previewOnly) { setPreviewRows(out); setPhase("idle"); }
        else {
          setRows(out); setFinancialXlsx({ b64: data.xlsx_b64, name: data.file_name || "financial_summary.xlsx" });
          setWarnings(out.filter(r => r.checks !== "verified").map(r => `${r.partner_name} ${r.fy}: ${r.checks}`));
          setPhase("done");
        }
      } catch (e) { setError(`Financial extraction failed: ${e.message}`); setPhase("idle"); }
      stopFileTimer(); setProgress(100); setProgressLabel("");
      return;
    }

    if (previewOnly) {
      setPhase("previewing"); setProgress(0); startFileTimer();
      const fd = new FormData();
      fd.append("pdf", snapFiles[0]); fd.append("schema", JSON.stringify(schema)); fd.append("preview_only", "true");
      try {
        const res = await fetch("/pdf-extractor/extract-custom", { method: "POST", credentials: "include", body: fd });
        const data = await res.json();
        if (data.error) throw new Error(data.error);
        setPreviewRows((data.rows || []).map(r => ({ ...r, _source: data.source_file || snapFiles[0].name })));
        setPhase("idle");
      } catch (e) { setError(`Preview failed: ${e.message}`); setPhase("idle"); }
      stopFileTimer();
      return;
    }

    // Full extraction — runs in context so survives page navigation.
    // Files run through a small concurrency-limited pool instead of one at a
    // time — the backend has multiple gunicorn workers and Ollama itself is
    // configured for parallel generation, so a multi-file batch was
    // previously many times slower than it needed to be, all serialized
    // through a single request at a time.
    setPhase("extracting"); setProgress(0); setRows([]); setWarnings([]);
    const allWarnings = [];
    startFileTimer(); // one running clock for the whole batch, not per file
    const allRows = [];
    const total = snapFiles.length;
    let completed = 0;
    const MAX_CONCURRENT = 3;

    async function processOne(file) {
      const fd = new FormData();
      fd.append("pdf", file); fd.append("schema", JSON.stringify(schema));
      try {
        const res = await fetch("/pdf-extractor/extract-custom", { method: "POST", credentials: "include", body: fd });
        const data = await res.json();
        if (data.error) { setError(`${file.name}: ${data.error}`); }
        else {
          (data.rows || []).forEach(r => allRows.push({ ...r, _source: data.source_file || file.name }));
          setRows([...allRows]); // Live update — visible from any page via header pill
          (data.warnings || []).forEach(w => allWarnings.push(`${file.name}: ${w}`));
          setWarnings([...allWarnings]);
        }
      } catch { setError(`${file.name}: network error`); }
      completed += 1;
      setProgress(Math.round((completed / total) * 90));
      setProgressLabel(`Processed ${completed}/${total} file${total !== 1 ? "s" : ""}…`);
    }

    let nextIndex = 0;
    async function worker() {
      while (nextIndex < snapFiles.length) {
        const file = snapFiles[nextIndex++];
        await processOne(file);
      }
    }
    await Promise.all(Array.from({ length: Math.min(MAX_CONCURRENT, total) }, worker));

    stopFileTimer();
    setProgress(100); setRows(allRows); setPreviewRows([]); setPhase("done");
    setProgressLabel("");
  }

  async function handleDownloadExcel(displayCols) {
    if (!rows.length) return;

    // Insurance Financials template — dedicated layout (Partner Name/Sap
    // Code/PAN header block + a metric-by-metric FY-comparison table with
    // ratios computed server-side), not the generic flat column table.
    if (activeTemplate === "insurance_financial") {
      if (!financialXlsx) return;
      const bin = atob(financialXlsx.b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = financialXlsx.name; a.click();
      return;
    }

    // Credit Note: ONE sheet, one row per PDF, with the file name as the last column.
    if (activeTemplate === "credit_note") {
      const res = await fetch("/pdf-extractor/download-excel-custom", {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ all_data: { "Credit Notes": rows }, columns: [...displayCols, { key: "_source", label: "Filename", type: "text" }] }),
      });
      if (!res.ok) return;
      const blob = await res.blob();
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "Credit_Notes_Data.xlsx"; a.click();
      return;
    }

    // Invoices: one sheet per vendor/brand. Decided from the rows (vendor_name present), not only the
    // selected template — the template state can be "custom"/null after edits or a refresh.
    const byVendor = activeTemplate === "invoice" || rows.some(r => String(r.vendor_name || "").trim());
    const allData = byVendor ? groupInvoiceRowsByVendor(rows) : {};
    if (!byVendor) {
      rows.forEach(r => { const s = r._source || "Data"; if (!allData[s]) allData[s] = []; allData[s].push(r); });
    }
    const res = await fetch("/pdf-extractor/download-excel-custom", {
      method: "POST", credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ all_data: allData, columns: displayCols }),
    });
    if (!res.ok) return;
    const blob = await res.blob();
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "extracted_data.xlsx"; a.click();
  }

  function handleClear() {
    stopFileTimer();
    setFiles([]); setRows([]); setPreviewRows([]); setError(""); setWarnings([]); setFinancialXlsx(null);
    setPhase("idle"); setProgress(0); setProgressLabel("");
    setDocFields([]); setRowFields([]); setActiveTemplate(null);
    setNlText(""); setUserRequest("");
  }

  return (
    <PDFExtractorContext.Provider value={{
      // Files
      files, setFiles,
      // Schema
      activeTemplate, setActiveTemplate,
      docFields, setDocFields,
      rowFields, setRowFields,
      hasRows, setHasRows,
      rowLabel, setRowLabel,
      userRequest, setUserRequest,
      nlText, setNlText,
      // Loading
      nlLoading, suggestLoading,
      // Extraction
      phase, progress, progressLabel,
      previewRows, rows,
      error, setError, warnings,
      elapsedSeconds, statusHint: statusHint(elapsedSeconds),
      // Actions
      applyTemplate, handleNLParse, handleAISuggest,
      runExtraction, handleDownloadExcel, handleClear,
    }}>
      {children}
    </PDFExtractorContext.Provider>
  );
}

export function usePDFExtractor() {
  return useContext(PDFExtractorContext);
}

// Keep old name for backward compat
export function useExtraction() {
  return useContext(PDFExtractorContext);
}
