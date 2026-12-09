"use client";
import { Icon } from "@/lib/agentUi";
import { useState, useRef, useCallback } from "react";
import PageWrapper from "@/components/PageWrapper";
import { usePDFExtractor } from "../ExtractionContext";

// ─── Templates ───────────────────────────────────────────────────────────────
const TEMPLATES = [
  {
    id: "invoice", label: "Invoice", icon: "receipt",
    doc_fields: [
      { key: "vendor_name", label: "Vendor Name", type: "text" },
      { key: "invoice_no", label: "Invoice No", type: "text" },
      { key: "invoice_date", label: "Invoice Date", type: "date" },
      { key: "po_no", label: "PO Number", type: "text" },
    ],
    row_fields: [
      { key: "line_no", label: "Line #", type: "number" },
      { key: "model_item_no", label: "Model / Item #", type: "text" },
      { key: "description", label: "Description", type: "text" },
      { key: "qty", label: "Qty", type: "number" },
      { key: "unit_price", label: "Unit Price", type: "currency" },
      { key: "amount", label: "Amount", type: "currency" },
      { key: "coo", label: "Country of Origin", type: "text" },
    ],
    has_rows: true, row_label: "Line Items",
    user_request: "Extract vendor name, invoice number, date, and PO number, plus every line item including line number, model/item number, description, quantity, unit price, amount, and country of origin",
  },
  {
    id: "resume", label: "Resume / CV", icon: "user",
    doc_fields: [
      { key: "full_name", label: "Full Name", type: "text" },
      { key: "email", label: "Email", type: "text" },
      { key: "phone", label: "Phone", type: "text" },
      { key: "location", label: "Location", type: "text" },
      { key: "linkedin", label: "LinkedIn / Portfolio", type: "text" },
      { key: "summary", label: "Professional Summary", type: "text" },
      { key: "skills", label: "Key Skills", type: "text" },
      { key: "education", label: "Education", type: "text" },
      { key: "total_experience", label: "Total Experience", type: "text" },
    ],
    row_fields: [
      { key: "company", label: "Company", type: "text" },
      { key: "role", label: "Role / Title", type: "text" },
      { key: "duration", label: "Duration", type: "text" },
      { key: "highlights", label: "Key Highlights", type: "text" },
    ],
    has_rows: true, row_label: "Work Experience",
    user_request: "Extract personal details, contact info, LinkedIn/portfolio link, professional summary, key skills, education, total years of experience, and full work experience history",
  },
  {
    // One row per credit-note PDF (2026-12-07). Every number/date is checked against the PDF's
    // own text on the server; a value not found there is highlighted yellow for review.
    id: "credit_note", label: "Credit Note", icon: "receipt",
    doc_fields: [
      { key: "credit_note_no", label: "Credit Note No", type: "text" },
      { key: "original_order_no", label: "Original Order No", type: "text" },
      { key: "credit_note_date", label: "Credit Note Date", type: "text" },
      { key: "description", label: "Description", type: "text" },
      { key: "quantity", label: "Quantity", type: "text" },
      { key: "subtotal", label: "Subtotal", type: "currency" },
      { key: "total_value", label: "Total Value", type: "currency" },
      { key: "preceding_invoice_no", label: "Preceding Invoice No", type: "text" },
    ],
    row_fields: [], has_rows: false, row_label: "Rows",
    user_request: "Extract ONE row from this credit note: Credit Note No, Original Order No, Credit Note Date, Description, Quantity, Subtotal, Total Value, Preceding Invoice No.\n"
      + "- Copy every number, date and ID EXACTLY as printed (same digits, sign and decimals) -- never round, add up or recompute.\n"
      + "- Description and Quantity come from the FIRST (main) line item of the credit note table, not from the sub-lines under it (warranty, shipping, etc.).\n"
      + "- Subtotal and Total Value come from the totals block at the end of the table (the lines labelled 'Subtotal' and 'Total Value').\n"
      + "- Preceding Invoice No comes from the 'Preceding Invoice No.' table; if there is none, use 'Original Invoice No.'.\n"
      + "- If a value is not printed in the document, leave it blank. If the file is not a credit note, leave every field blank.",
  },
  {
    // Same engine + workbook as the Credit Agent (/pdf-extractor/extract-financial ->
    // services/credit_financials.py + credit_template.py): numbers are read by code and the
    // Excel is the credit team's current Financial template. Columns below = every template row
    // (inputs + calculated rows, same formulas as the workbook); amounts in Rs Crore.
    id: "insurance_financial", label: "Insurance Financials", icon: "bank",
    doc_fields: [
      { key: "partner_name", label: "Partner Name", type: "text" },
      { key: "pan_no", label: "PAN NO", type: "text" },
      { key: "fy", label: "FY", type: "text" },
      { key: "Turnover", label: "Turnover (₹ Cr)", type: "number" },
      { key: "GP", label: "GP (₹ Cr)", type: "number" },
      { key: "GP%", label: "GP%", type: "number" },
      { key: "EBITA", label: "EBITA (₹ Cr)", type: "number" },
      { key: "EBITA%", label: "EBITA%", type: "number" },
      { key: "Interest Cost", label: "Interest Cost (₹ Cr)", type: "number" },
      { key: "Tax", label: "Tax (₹ Cr)", type: "number" },
      { key: "Depreciation", label: "Depreciation (₹ Cr)", type: "number" },
      { key: "PAT", label: "PAT (₹ Cr)", type: "number" },
      { key: "PAT%", label: "PAT%", type: "number" },
      { key: "Share Capital", label: "Share Capital (₹ Cr)", type: "number" },
      { key: "Reserves & Surplus", label: "Reserves & Surplus (₹ Cr)", type: "number" },
      { key: "Networth", label: "Networth (₹ Cr)", type: "number" },
      { key: "Secured loans (Current Liabilities)", label: "Secured loans (Current Liabilities) (₹ Cr)", type: "number" },
      { key: "Unsecured loans (Current Liabilities)", label: "Unsecured loans (Current Liabilities) (₹ Cr)", type: "number" },
      { key: "Sundry Creditors", label: "Sundry Creditors (₹ Cr)", type: "number" },
      { key: "Other current Liabilities", label: "Other current Liabilities (₹ Cr)", type: "number" },
      { key: "Secured loans (Non current Liabilities)", label: "Secured loans (Non current Liabilities) (₹ Cr)", type: "number" },
      { key: "Unsecured loans (Non current Liabilities)", label: "Unsecured loans (Non current Liabilities) (₹ Cr)", type: "number" },
      { key: "Other Non current Liabilities", label: "Other Non current Liabilities (₹ Cr)", type: "number" },
      { key: "Capital Employed", label: "Capital Employed (₹ Cr)", type: "number" },
      { key: "Closing Stock", label: "Closing Stock (₹ Cr)", type: "number" },
      { key: "Sundry Debtors", label: "Sundry Debtors (₹ Cr)", type: "number" },
      { key: "Cash & cash equivalent", label: "Cash & cash equivalent (₹ Cr)", type: "number" },
      { key: "Current Investments", label: "Current Investments (₹ Cr)", type: "number" },
      { key: "Short term Loans and Advance", label: "Short term Loans and Advance (₹ Cr)", type: "number" },
      { key: "Other current assets", label: "Other current assets (₹ Cr)", type: "number" },
      { key: "Fixed Assets", label: "Fixed Assets (₹ Cr)", type: "number" },
      { key: "Long term Loans and Advance", label: "Long term Loans and Advance (₹ Cr)", type: "number" },
      { key: "other Non current Assets", label: "other Non current Assets (₹ Cr)", type: "number" },
      { key: "Total Asset", label: "Total Asset (₹ Cr)", type: "number" },
      { key: "Total Liabilities", label: "Total Liabilities (₹ Cr)", type: "number" },
      { key: "Difference check", label: "Difference check (₹ Cr)", type: "number" },
      { key: "Inventory Days", label: "Inventory Days (days)", type: "number" },
      { key: "Debtors Days", label: "Debtors Days (days)", type: "number" },
      { key: "Creditors Days", label: "Creditors Days (days)", type: "number" },
      { key: "Current Ratio", label: "Current Ratio", type: "number" },
      { key: "Debt Equity Ratio", label: "Debt Equity Ratio", type: "number" },
      { key: "TOL/TNW", label: "TOL/TNW", type: "number" },
      { key: "ROCE (on closing)", label: "ROCE (on closing) (%)", type: "number" },
      { key: "ROE (on closing)", label: "ROE (on closing) (%)", type: "number" },
      { key: "ROCE Average", label: "ROCE Average (%)", type: "number" },
      { key: "ROE Average", label: "ROE Average (%)", type: "number" },
      { key: "checks", label: "Checks", type: "text" },
    ],
    row_fields: [], has_rows: false, row_label: "Rows",
    user_request: "Insurance Financials — filled by the Credit Agent engine (credit team's Financial template).",
  },
  {
    id: "custom", label: "Custom", icon: "sliders",
    doc_fields: [], row_fields: [], has_rows: true, row_label: "Rows",
    user_request: "",
  },
];

const FIELD_TYPES = [
  { value: "text", label: "Text", color: "rgba(255,255,255,0.5)" },
  { value: "number", label: "Number", color: "#2563eb" },
  { value: "date", label: "Date", color: "var(--pa-d)" },
  { value: "currency", label: "Currency", color: "#d97706" },
  { value: "yesno", label: "Yes/No", color: "var(--pa)" },
];

function typeColor(t) { return FIELD_TYPES.find(f => f.value === t)?.color || "#6b7280"; }

function rowConfidence(row, keys) {
  if (!keys.length) return 1;
  const filled = keys.filter(k => row[k] !== "" && row[k] != null).length;
  return filled / keys.length;
}

function toCSV(rows, cols) {
  const header = cols.map(c => `"${c.label}"`).join(",");
  const body = rows.map(r => cols.map(c => `"${(r[c.key] ?? "").toString().replace(/"/g, '""')}"`).join(",")).join("\n");
  return header + "\n" + body;
}

// ─── Sub-components ──────────────────────────────────────────────────────────
function FieldChip({ field, onRemove }) {
  const color = typeColor(field.type);
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 5, padding: "4px 10px 4px 8px", background: `color-mix(in srgb, ${color} 7%, transparent)`, border: `1px solid color-mix(in srgb, ${color} 19%, transparent)`, borderRadius: 99, fontSize: 12, fontWeight: 500, color }}>
      <span style={{ maxWidth: 130, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{field.label}</span>
      <span style={{ fontSize: 9, opacity: 0.6, background: `color-mix(in srgb, ${color} 13%, transparent)`, borderRadius: 4, padding: "1px 4px", textTransform: "uppercase" }}>{field.type}</span>
      {onRemove && (
        <button onClick={onRemove} style={{ background: "none", border: "none", cursor: "pointer", color, fontSize: 13, padding: "0 0 0 2px", lineHeight: 1, opacity: 0.6 }}
          onMouseEnter={e => e.currentTarget.style.opacity = 1} onMouseLeave={e => e.currentTarget.style.opacity = 0.6}>×</button>
      )}
    </div>
  );
}

function AddFieldInline({ onAdd, placeholder = "Field name…" }) {
  const [label, setLabel] = useState("");
  const [type, setType] = useState("text");
  const [open, setOpen] = useState(false);
  const composingRef = useRef(false);
  if (!open) return (
    <button onClick={() => setOpen(true)}
      style={{ display: "flex", alignItems: "center", gap: 5, padding: "4px 10px", background: "transparent", border: "1px dashed #d1d5db", borderRadius: 99, fontSize: 12, color: "rgba(255,255,255,0.45)", cursor: "pointer" }}
      onMouseEnter={e => { e.currentTarget.style.borderColor = "var(--pa)"; e.currentTarget.style.color = "var(--pa)"; }}
      onMouseLeave={e => { e.currentTarget.style.borderColor = "rgba(255,255,255,0.22)"; e.currentTarget.style.color = "rgba(255,255,255,0.45)"; }}>
      + Add field
    </button>
  );
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
      <input autoFocus value={label} onChange={e => setLabel(e.target.value)} placeholder={placeholder}
        onCompositionStart={() => { composingRef.current = true; }}
        onCompositionEnd={() => { composingRef.current = false; }}
        onKeyDown={e => {
          if (e.key === "Enter" && !composingRef.current && label.trim()) {
            onAdd({ key: label.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_"), label: label.trim(), type });
            setLabel(""); setOpen(false);
          }
          if (e.key === "Escape") { setOpen(false); setLabel(""); }
        }}
        style={{ padding: "4px 10px", border: "1px solid var(--pa)", borderRadius: 8, fontSize: 12, outline: "none", width: 140, color: "#fff" }} />
      <select value={type} onChange={e => setType(e.target.value)}
        style={{ padding: "4px 6px", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 8, fontSize: 11, color: "rgba(255,255,255,0.85)", background: "rgba(255,255,255,0.07)" }}>
        {FIELD_TYPES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
      </select>
      <button onClick={() => { if (label.trim()) { onAdd({ key: label.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_"), label: label.trim(), type }); } setLabel(""); setOpen(false); }}
        style={{ padding: "4px 12px", background: "var(--pa)", color: "#fff", border: "none", borderRadius: 8, fontSize: 12, cursor: "pointer", fontWeight: 600 }}>Add</button>
      <button onClick={() => { setOpen(false); setLabel(""); }}
        style={{ padding: "4px 8px", background: "none", border: "none", fontSize: 12, color: "rgba(255,255,255,0.45)", cursor: "pointer" }}>Cancel</button>
    </div>
  );
}

function ResultsTable({ rows, displayCols, onDownloadExcel, onDownloadCSV, onDownloadJSON, loading }) {
  const [filter, setFilter] = useState("all");
  const sources = [...new Set(rows.map(r => r._source || "Unknown"))];
  const filtered = filter === "all" ? rows : rows.filter(r => (r._source || "Unknown") === filter);
  const keys = displayCols.map(c => c.key);

  if (!rows.length) return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 12, padding: 40, color: "rgba(255,255,255,0.45)" }}>
      <Icon name="clipboard" size={44} strokeWidth={1.4} />
      <p style={{ fontSize: 14, fontWeight: 500, margin: 0 }}>No data extracted yet</p>
      <p style={{ fontSize: 13, margin: 0, textAlign: "center" }}>Configure your fields and click Extract</p>
    </div>
  );

  const high = rows.filter(r => rowConfidence(r, keys) >= 0.75).length;
  const med  = rows.filter(r => { const c = rowConfidence(r, keys); return c >= 0.4 && c < 0.75; }).length;
  const low  = rows.filter(r => rowConfidence(r, keys) < 0.4).length;

  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid rgba(255,255,255,0.06)", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div>
          <p style={{ fontSize: 14, fontWeight: 700, color: "#fff", margin: 0 }}>{rows.length} rows extracted</p>
          <div style={{ display: "flex", gap: 10, marginTop: 3 }}>
            <span style={{ fontSize: 11, color: "#16a34a", fontWeight: 600 }}>● {high} high</span>
            <span style={{ fontSize: 11, color: "#d97706", fontWeight: 600 }}>● {med} medium</span>
            {low > 0 && <span style={{ fontSize: 11, color: "#ef4444", fontWeight: 600 }}>● {low} low confidence</span>}
          </div>
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          {[
            { label: "Excel", action: onDownloadExcel, bg: "var(--pa)" },
            { label: "CSV", action: onDownloadCSV, bg: "#3b82f6" },
            { label: "JSON", action: onDownloadJSON, bg: "var(--pa)" },
          ].map(b => (
            <button key={b.label} onClick={b.action} disabled={loading}
              style={{ padding: "6px 14px", background: b.bg, color: "#fff", border: "none", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: "pointer", opacity: loading ? 0.6 : 1 }}>
              ↓ {b.label}
            </button>
          ))}
        </div>
      </div>

      {sources.length > 1 && (
        <div style={{ display: "flex", gap: 0, borderBottom: "1px solid rgba(255,255,255,0.06)", overflowX: "auto", padding: "0 14px", flexShrink: 0 }}>
          {[["all", `All (${rows.length})`], ...sources.map(s => [s, `${s} (${rows.filter(r => (r._source || "Unknown") === s).length})`])].map(([val, lbl]) => (
            <button key={val} onClick={() => setFilter(val)}
              style={{ padding: "8px 14px", fontSize: 11.5, fontWeight: 600, border: "none", background: "none", cursor: "pointer", color: filter === val ? "var(--pa)" : "rgba(255,255,255,0.45)", borderBottom: filter === val ? "2px solid var(--pa)" : "2px solid transparent", whiteSpace: "nowrap", flexShrink: 0 }}>
              {lbl}
            </button>
          ))}
        </div>
      )}

      <div style={{ flex: 1, overflowY: "auto", overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
          <thead>
            <tr style={{ background: "rgba(255,255,255,0.04)", position: "sticky", top: 0, zIndex: 1 }}>
              {displayCols.map(c => (
                <th key={c.key} style={{ padding: "9px 14px", textAlign: "left", fontWeight: 600, color: "rgba(255,255,255,0.85)", borderBottom: "1px solid #e5e7eb", whiteSpace: "nowrap", fontSize: 11.5 }}>
                  <span style={{ color: typeColor(c.type), marginRight: 4, fontSize: 9 }}>■</span>{c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.map((row, i) => {
              // Every row renders identically now (dark background, white
              // text) regardless of extraction confidence -- confidence is
              // still visible via the High/Medium/Low counts above the
              // table, it just no longer changes each row's own look.
              return (
                <tr key={i} style={{ borderBottom: "1px solid rgba(255,255,255,0.06)", background: "transparent" }}
                  onMouseEnter={e => e.currentTarget.style.background = "rgba(255,255,255,0.03)"}
                  onMouseLeave={e => e.currentTarget.style.background = "transparent"}>
                  {displayCols.map(c => (
                    <td key={c.key} title={(row._flags || []).includes(c.key) ? "Not found in the PDF text — please check" : undefined} style={{ padding: "8px 14px", color: row[c.key] ? "rgba(255,255,255,0.92)" : "rgba(255,255,255,0.3)", whiteSpace: "nowrap", maxWidth: 240, overflow: "hidden", textOverflow: "ellipsis", ...((row._flags || []).includes(c.key) ? { background: "rgba(250,204,21,0.22)", color: "#fde68a" } : {}) }}>
                      {row[c.key] ?? "—"}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ─── Main Page ────────────────────────────────────────────────────────────────
export default function PDFExtractorPage() {
  const {
    files, setFiles,
    activeTemplate, docFields, setDocFields, rowFields, setRowFields,
    hasRows, setHasRows, rowLabel, setRowLabel,
    nlText, setNlText, nlLoading, suggestLoading,
    phase, progress, progressLabel, previewRows, rows, error, setError, warnings,
    elapsedSeconds, statusHint,
    applyTemplate, handleNLParse, handleAISuggest,
    runExtraction, handleDownloadExcel, handleClear,
  } = usePDFExtractor();

  const [dragging, setDragging] = useState(false);
  const fileInputRef = useRef(null);
  const nlComposingRef = useRef(false);

  // Case-insensitive — "Invoice.PDF" was previously dropped silently, so the
  // upload looked like it did nothing at all.
  const addPdfs = useCallback((list) => {
    const all = Array.from(list || []);
    const pdfs = all.filter(f => f.name.toLowerCase().endsWith(".pdf") || f.type === "application/pdf");
    if (all.length > pdfs.length) setError(`Skipped ${all.length - pdfs.length} non-PDF file(s) — only PDFs are supported.`);
    else setError("");
    if (pdfs.length) setFiles(p => [...p, ...pdfs]);
  }, [setFiles, setError]);

  const onDrop = useCallback((e) => {
    e.preventDefault(); setDragging(false);
    addPdfs(e.dataTransfer.files);
  }, [addPdfs]);

  // Reset the input so re-selecting the same file (e.g. after removing it) fires onChange again
  const onFileChange = (e) => { addPdfs(e.target.files); e.target.value = ""; };
  const removeFile = (i) => setFiles(p => p.filter((_, idx) => idx !== i));

  const seenKeys = new Set();
  const displayCols = [...docFields, ...rowFields]
    .map(f => ({ ...f }))
    .filter(f => {
      if (seenKeys.has(f.key)) return false;
      seenKeys.add(f.key);
      return true;
    });
  const hasSchema = docFields.length > 0 || rowFields.length > 0;
  const busy = phase === "extracting" || phase === "previewing" || nlLoading || suggestLoading;
  const tableRows = phase === "done" ? rows : previewRows;

  function handleDownloadCSV() {
    if (!rows.length) return;
    const csv = toCSV(rows, displayCols);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "extracted_data.csv"; a.click();
  }

  function handleDownloadJSON() {
    if (!rows.length) return;
    const clean = rows.map(r => { const o = {}; displayCols.forEach(c => { o[c.key] = r[c.key] ?? ""; }); return o; });
    const blob = new Blob([JSON.stringify(clean, null, 2)], { type: "application/json" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "extracted_data.json"; a.click();
  }

  return (
    <PageWrapper>
      <style>{`
        @keyframes slideIn{from{opacity:0;transform:translateX(-8px)}to{opacity:1;transform:translateX(0)}}
        @keyframes fadeUp{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:translateY(0)}}
        @keyframes spin{to{transform:rotate(360deg)}}
        .field-in{animation:slideIn .25s ease both}
        .row-in{animation:fadeUp .2s ease both}
        .drop-zone:hover{background:#f5f3ff !important;border-color:var(--pa) !important}
        .tpl-btn:hover{border-color:var(--pa) !important;color:var(--pa) !important;background:#f5f3ff !important}
        .extractor-grid { display: grid; grid-template-columns: 1fr; gap: 18px; align-items: start; }
        @media (min-width: 768px) { .extractor-grid { grid-template-columns: 360px 1fr; } }
      `}</style>

      <div style={{ marginBottom: 22 }}>
        <p style={{ color: "var(--pa)", fontSize: 11, fontWeight: 600, letterSpacing: ".1em", textTransform: "uppercase", marginBottom: 5 }}>Document Intelligence</p>
        <h1 style={{ fontSize: 26, fontWeight: 800, color: "#fff", margin: 0, letterSpacing: "-0.02em" }}>Universal PDF Extractor</h1>
        <p style={{ fontSize: 13, color: "rgba(255,255,255,0.45)", marginTop: 4 }}>
          Extract any data from any PDF — define what you need, AI does the rest.
          {phase === "extracting" && <span style={{ color: "var(--pa)", fontWeight: 600, marginLeft: 8 }}>Running in background — you can switch pages freely.</span>}
        </p>
      </div>

      <div className="extractor-grid">

        {/* ── Left panel ─────────────────────────────────────────────── */}
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>

          {/* 1. Upload */}
          <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", padding: 18 }}>
            <p style={{ fontSize: 11, fontWeight: 700, color: "var(--pa)", textTransform: "uppercase", letterSpacing: ".1em", marginBottom: 12 }}>① Upload PDFs</p>
            <div className="drop-zone" onDragOver={e => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={onDrop} onClick={() => fileInputRef.current?.click()}
              style={{ border: `2px dashed ${dragging ? "var(--pa)" : "rgba(255,255,255,0.14)"}`, borderRadius: 10, padding: "22px 16px", textAlign: "center", cursor: "pointer", background: dragging ? "rgba(var(--pa-rgb),0.1)" : "rgba(255,255,255,0.04)", transition: "all .2s" }}>
              <div style={{ display: "flex", justifyContent: "center", color: "var(--pa)", marginBottom: 6 }}><Icon name="upload" size={28} /></div>
              <p style={{ fontSize: 13, fontWeight: 600, color: "rgba(255,255,255,0.85)", margin: 0 }}>Drop PDFs here</p>
              <p style={{ fontSize: 11.5, color: "rgba(255,255,255,0.45)", margin: "3px 0 0" }}>Multiple files · or <span style={{ color: "var(--pa)", fontWeight: 500 }}>browse</span></p>
              <input ref={fileInputRef} type="file" multiple accept=".pdf" style={{ display: "none" }} onChange={onFileChange} />
            </div>

            {files.length > 0 && (
              <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 5 }}>
                {files.map((f, i) => (
                  <div key={i} className="field-in" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "7px 10px", background: "rgba(var(--pa-rgb),0.1)", borderRadius: 8, border: "1px solid rgba(var(--pa-rgb),0.2)" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                      <span style={{ display: "flex", color: "var(--pa)" }}><Icon name="file" size={15} /></span>
                      <div>
                        <p style={{ fontSize: 11.5, fontWeight: 600, color: "rgba(255,255,255,0.85)", margin: 0, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{f.name}</p>
                        <p style={{ fontSize: 10.5, color: "rgba(255,255,255,0.45)", margin: 0 }}>{(f.size / 1024).toFixed(1)} KB</p>
                      </div>
                    </div>
                    {!busy && <button onClick={() => removeFile(i)} style={{ background: "none", border: "none", color: "rgba(255,255,255,0.45)", cursor: "pointer", fontSize: 15, padding: "0 2px" }}>✕</button>}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 2. Configure */}
          <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", padding: 18 }}>
            <p style={{ fontSize: 11, fontWeight: 700, color: "var(--pa)", textTransform: "uppercase", letterSpacing: ".1em", marginBottom: 12 }}>② What to Extract</p>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 14 }}>
              {TEMPLATES.map(t => (
                <button key={t.id} className="tpl-btn" onClick={() => applyTemplate(t)}
                  style={{ padding: "5px 12px", fontSize: 12, fontWeight: 600, border: `1px solid ${activeTemplate === t.id ? "var(--pa)" : "rgba(255,255,255,0.14)"}`, borderRadius: 99, background: activeTemplate === t.id ? "rgba(var(--pa-rgb),0.15)" : "rgba(255,255,255,0.06)", color: activeTemplate === t.id ? "var(--pa-xl)" : "rgba(255,255,255,0.78)", cursor: "pointer", display: "flex", alignItems: "center", gap: 4, transition: "all .15s" }}>
                  <Icon name={t.icon} size={13} /> {t.label}
                </button>
              ))}
            </div>

            <div style={{ marginBottom: 10 }}>
              <p style={{ fontSize: 11, fontWeight: 600, color: "rgba(255,255,255,0.5)", marginBottom: 6 }}>Or describe in plain words:</p>
              <div style={{ display: "flex", gap: 6 }}>
                <input value={nlText} onChange={e => setNlText(e.target.value)}
                  onCompositionStart={() => { nlComposingRef.current = true; }}
                  onCompositionEnd={() => { nlComposingRef.current = false; }}
                  onKeyDown={e => { if (e.key === "Enter" && !nlComposingRef.current && !nlLoading) handleNLParse(); }}
                  placeholder="e.g. vendor name, invoice date, all line items with price…"
                  style={{ flex: 1, padding: "8px 12px", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 8, fontSize: 12.5, outline: "none", color: "#fff", background: "rgba(255,255,255,0.04)" }} />
                <button onClick={handleNLParse} disabled={!nlText.trim() || nlLoading}
                  style={{ padding: "8px 14px", background: !nlText.trim() || nlLoading ? "rgba(255,255,255,0.06)" : "var(--pa)", color: !nlText.trim() || nlLoading ? "rgba(255,255,255,0.45)" : "#fff", border: "none", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: !nlText.trim() || nlLoading ? "not-allowed" : "pointer" }}>
                  {nlLoading ? "…" : "→"}
                </button>
              </div>
            </div>

            <button onClick={handleAISuggest} disabled={!files.length || suggestLoading}
              style={{ width: "100%", padding: "8px 14px", background: !files.length || suggestLoading ? "rgba(255,255,255,0.04)" : "rgba(var(--pa-rgb),0.12)", border: `1px solid ${!files.length ? "rgba(255,255,255,0.14)" : "rgba(var(--pa-rgb),0.4)"}`, borderRadius: 8, fontSize: 12.5, fontWeight: 600, color: !files.length || suggestLoading ? "rgba(255,255,255,0.45)" : "var(--pa)", cursor: !files.length || suggestLoading ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", gap: 6 }}>
              {suggestLoading
                ? <><span style={{ display: "inline-block", width: 12, height: 12, border: "2px solid var(--pa)", borderTopColor: "transparent", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /> Scanning PDF…</>
                : <><span>✦</span> AI Suggest Fields from PDF</>}
            </button>
            {error && !hasSchema && (
              <p style={{ color: "#ef4444", fontSize: 12, background: "rgba(239,68,68,0.15)", padding: "8px 12px", borderRadius: 8, margin: "4px 0 0" }}>{error}</p>
            )}
          </div>

          {/* 3. Fields */}
          {hasSchema && (
            <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", padding: 18, animation: "fadeUp .25s ease" }}>
              <p style={{ fontSize: 11, fontWeight: 700, color: "var(--pa)", textTransform: "uppercase", letterSpacing: ".1em", marginBottom: 14 }}>③ Fields</p>

              <div style={{ marginBottom: 16 }}>
                <p style={{ fontSize: 12, fontWeight: 600, color: "rgba(255,255,255,0.85)", margin: "0 0 8px" }}>
                  Document-level <span style={{ color: "rgba(255,255,255,0.45)", fontWeight: 400 }}>(one value per file)</span>
                </p>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {docFields.map((f, i) => (
                    <div key={i} className="field-in">
                      <FieldChip field={f} onRemove={() => setDocFields(p => p.filter((_, idx) => idx !== i))} />
                    </div>
                  ))}
                  <AddFieldInline onAdd={f => setDocFields(p => [...p, f])} placeholder="e.g. Vendor Name…" />
                </div>
              </div>

              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                  <label style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 12, fontWeight: 600, color: "rgba(255,255,255,0.85)", cursor: "pointer" }}>
                    <input type="checkbox" checked={hasRows} onChange={e => setHasRows(e.target.checked)} style={{ accentColor: "var(--pa)" }} />
                    Row-level <span style={{ color: "rgba(255,255,255,0.45)", fontWeight: 400 }}>(repeating entries)</span>
                  </label>
                  {hasRows && (
                    <input value={rowLabel} onChange={e => setRowLabel(e.target.value)} placeholder="Label…"
                      style={{ padding: "2px 8px", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 6, fontSize: 11, color: "rgba(255,255,255,0.85)", width: 90 }} />
                  )}
                </div>
                {hasRows && (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {rowFields.map((f, i) => (
                      <div key={i} className="field-in">
                        <FieldChip field={f} onRemove={() => setRowFields(p => p.filter((_, idx) => idx !== i))} />
                      </div>
                    ))}
                    <AddFieldInline onAdd={f => setRowFields(p => [...p, f])} placeholder="e.g. Product Name…" />
                  </div>
                )}
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 14, paddingTop: 12, borderTop: "1px solid rgba(255,255,255,0.06)" }}>
                {FIELD_TYPES.map(t => (
                  <span key={t.value} style={{ fontSize: 10.5, color: t.color, display: "flex", alignItems: "center", gap: 3 }}>
                    <span style={{ background: t.color, width: 7, height: 7, borderRadius: 2, display: "inline-block" }} /> {t.label}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* 4. Actions */}
          {hasSchema && files.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {(phase === "extracting" || phase === "previewing") && (
                <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 10, border: "1px solid rgba(255,255,255,0.1)", padding: "12px 16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6, gap: 8 }}>
                    <span style={{ fontSize: 12, color: "var(--pa)", fontWeight: 600, display: "flex", alignItems: "center", gap: 6 }}>
                      <span style={{ width: 7, height: 7, borderRadius: "50%", background: "var(--pa)", flexShrink: 0, animation: "pex-pulse 1.1s ease-in-out infinite" }} />
                      {progressLabel || (phase === "previewing" ? "Generating preview…" : "Extracting…")}
                    </span>
                    <span style={{ fontSize: 12, color: "rgba(255,255,255,0.7)", fontVariantNumeric: "tabular-nums", flexShrink: 0 }}>
                      ⏱ {Math.floor(elapsedSeconds / 60)}m {String(elapsedSeconds % 60).padStart(2, "0")}s
                    </span>
                    <span style={{ fontSize: 12, color: "rgba(255,255,255,0.45)", flexShrink: 0 }}>{progress}%</span>
                  </div>
                  <div style={{ height: 5, background: "#ede9fe", borderRadius: 99, overflow: "hidden" }}>
                    <div style={{ height: "100%", background: "linear-gradient(90deg,var(--pa),var(--pa-dd))", borderRadius: 99, width: `${progress}%`, transition: "width .3s ease" }} />
                  </div>
                  {statusHint && (
                    <p style={{ fontSize: 11.5, color: "#fbbf24", margin: "8px 0 0", fontWeight: 500 }}>{statusHint}</p>
                  )}
                  {phase === "extracting" && (
                    <p style={{ fontSize: 11, color: "rgba(255,255,255,0.45)", margin: "6px 0 0" }}>You can navigate to other pages — extraction continues in background.</p>
                  )}
                  <style>{`@keyframes pex-pulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.4;transform:scale(.7)}}`}</style>
                </div>
              )}
              {error && <p style={{ color: "#ef4444", fontSize: 12, background: "rgba(239,68,68,0.15)", padding: "8px 12px", borderRadius: 8, margin: 0 }}>{error}</p>}
              {warnings?.length > 0 && (
                <div style={{ color: "#fbbf24", fontSize: 12, background: "rgba(245,158,11,0.15)", padding: "8px 12px", borderRadius: 8, margin: 0 }}>
                  {warnings.map((w, i) => <div key={i}>⚠ {w}</div>)}
                </div>
              )}
              <div style={{ display: "flex", gap: 8 }}>
                <button onClick={() => runExtraction(true)} disabled={busy}
                  style={{ flex: 1, height: 40, background: busy ? "rgba(255,255,255,0.06)" : "rgba(var(--pa-rgb),0.12)", color: busy ? "rgba(255,255,255,0.45)" : "var(--pa)", border: "1px solid rgba(var(--pa-rgb),0.2)", borderRadius: 10, fontSize: 13, fontWeight: 600, cursor: busy ? "not-allowed" : "pointer" }}>
                  {phase === "previewing" ? "Previewing…" : "Preview"}
                </button>
                <button onClick={() => runExtraction(false)} disabled={busy}
                  style={{ flex: 2, height: 40, background: busy ? "rgba(255,255,255,0.14)" : "linear-gradient(135deg,var(--pa),var(--pa-dd))", color: busy ? "rgba(255,255,255,0.45)" : "#fff", border: "none", borderRadius: 10, fontSize: 13, fontWeight: 700, cursor: busy ? "not-allowed" : "pointer", boxShadow: busy ? "none" : "0 2px 12px rgba(var(--pa-rgb),0.3)" }}>
                  {phase === "extracting" ? "Extracting…" : `Extract ${files.length > 1 ? `${files.length} Files` : "PDF"}`}
                </button>
              </div>
              {(phase === "done" || previewRows.length > 0) && !busy && (
                <button onClick={handleClear} style={{ height: 36, background: "none", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 10, fontSize: 13, color: "rgba(255,255,255,0.5)", cursor: "pointer" }}>
                  ↺ Start over
                </button>
              )}
            </div>
          )}
        </div>

        {/* ── Right panel ────────────────────────────────────────────── */}
        <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", display: "flex", flexDirection: "column", overflow: "hidden", minHeight: 480 }}>
          <div style={{ padding: "14px 18px", borderBottom: "1px solid rgba(255,255,255,0.06)", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <div>
              <p style={{ fontSize: 14, fontWeight: 700, color: "#fff", margin: 0 }}>
                {phase === "done" ? "Extracted Data" : previewRows.length > 0 ? "Preview — first file" : "Results"}
              </p>
              <p style={{ fontSize: 12, color: "rgba(255,255,255,0.45)", margin: "2px 0 0" }}>
                {phase === "extracting"
                  ? `${rows.length} rows so far… extracting ${files.length} file${files.length !== 1 ? "s" : ""}`
                  : phase === "done"
                  ? `${rows.length} row${rows.length !== 1 ? "s" : ""} from ${files.length} file${files.length !== 1 ? "s" : ""}`
                  : previewRows.length > 0
                  ? `${previewRows.length} row${previewRows.length !== 1 ? "s" : ""} — looks right? Click Extract All`
                  : "Extracted rows will appear here"}
              </p>
            </div>
            {previewRows.length > 0 && phase !== "done" && !busy && (
              <button onClick={() => runExtraction(false)}
                style={{ padding: "6px 16px", background: "linear-gradient(135deg,var(--pa),var(--pa-dd))", color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 700, cursor: "pointer", boxShadow: "0 2px 8px rgba(var(--pa-rgb),0.25)" }}>
                Looks good — Extract All 
              </button>
            )}
          </div>

          {tableRows.length > 0 && (
            <div style={{ display: "flex", gap: 16, padding: "8px 18px", background: "rgba(255,255,255,0.04)", borderBottom: "1px solid rgba(255,255,255,0.06)", fontSize: 11 }}>
              <span style={{ color: "rgba(255,255,255,0.85)", fontWeight: 600 }}>Confidence:</span>
              <span style={{ color: "#16a34a" }}>● High (&gt;75% fields filled)</span>
              <span style={{ color: "#d97706" }}>● Medium (40–75%)</span>
              <span style={{ color: "#ef4444" }}>● Low (&lt;40%)</span>
            </div>
          )}

          <ResultsTable
            rows={tableRows}
            displayCols={displayCols}
            onDownloadExcel={() => handleDownloadExcel(displayCols)}
            onDownloadCSV={handleDownloadCSV}
            onDownloadJSON={handleDownloadJSON}
            loading={busy}
          />
        </div>
      </div>
    </PageWrapper>
  );
}
