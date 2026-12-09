"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import PageWrapper from "@/components/PageWrapper";
import { useParquetConverter, VIEW_PAGE_SIZE } from "./context";

// ─── utils ───────────────────────────────────────────────────────────────────

function formatSize(bytes) {
  if (!bytes) return "0 B";
  const k = 1024, s = ["B", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + " " + s[i];
}

function fmtLimit(n) {
  return n >= 1073741824 ? `${+(n / 1073741824).toFixed(1)} GB` : `${Math.round(n / 1048576)} MB`;
}

// ─── micro-components ─────────────────────────────────────────────────────────

function Elapsed({ since }) {
  const [now, setNow] = useState(since || 0);
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  if (!since) return null;
  const s = Math.max(0, Math.floor((now - since) / 1000));
  return <span style={{ fontVariantNumeric: "tabular-nums" }}>{Math.floor(s / 60)}:{String(s % 60).padStart(2, "0")}</span>;
}

// Saves the Parquet in My Files (once) and opens My Files chat with it selected.
function AnalyseButton({ state, onClick, small }) {
  const busy = state === "saving";
  const failed = state && state !== "saving" && state !== "saved";
  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
      <button onClick={onClick} disabled={busy} title="Save to My Files and ask questions about this data"
        style={{ display: "flex", alignItems: "center", gap: 8, padding: small ? "6px 14px" : "0.85rem 2rem", background: "#7c3aed", color: "#fff", border: "none", borderRadius: small ? 8 : 12, fontSize: small ? 12 : 14, fontWeight: 700, cursor: busy ? "wait" : "pointer", opacity: busy ? 0.7 : 1 }}>
        <svg width={small ? 12 : 16} height={small ? 12 : 16} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
        {busy ? "Opening…" : small ? "Analyse" : "Analyse in Chat"}
      </button>
      {failed && <span style={{ fontSize: 11, color: "#dc2626", maxWidth: 260, textAlign: "center" }}>{state}</span>}
    </div>
  );
}

function SaveButton({ state, onClick, label = "Save to My Files", small }) {
  const saving = state === "saving", saved = state === "saved";
  const failed = state && !saving && !saved;
  return (
    <span style={{ display: "inline-flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
      <button onClick={onClick} disabled={saving || saved}
        style={{ display: "flex", alignItems: "center", gap: 8, padding: small ? "6px 14px" : "0.85rem 2rem", background: saved ? "#dcfce7" : "#0369a1", color: saved ? "#16a34a" : "#fff", border: "none", borderRadius: small ? 8 : 12, fontSize: small ? 12 : 14, fontWeight: 700, cursor: saving || saved ? "default" : "pointer", opacity: saving ? 0.7 : 1 }}>
        {saved ? "✓ Saved in My Files" : saving ? "Saving…" : label}
      </button>
      {failed && <span style={{ fontSize: 11.5, color: "#dc2626", maxWidth: 260 }}>{state}</span>}
    </span>
  );
}

function Spinner({ size = 28, color = "var(--app-purple)" }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" style={{ animation: "spin 0.8s linear infinite" }}>
      <circle cx="12" cy="12" r="10" stroke={color} strokeWidth="2.5" strokeOpacity="0.2" />
      <path d="M12 2a10 10 0 0 1 10 10" stroke={color} strokeWidth="2.5" strokeLinecap="round" />
    </svg>
  );
}

function Stat({ label, value, sub, color = "var(--app-purple)" }) {
  return (
    <div style={{ background: "var(--app-card)", borderRadius: 12, padding: "16px 20px", borderTop: `3px solid ${color}`, boxShadow: "0 1px 4px rgba(0,0,0,0.06)", flex: 1, minWidth: 130 }}>
      <div style={{ fontSize: 11, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 6 }}>{label}</div>
      <div style={{ fontSize: 22, fontWeight: 800, color: "var(--app-text)" }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: "var(--app-text-muted)", marginTop: 2 }}>{sub}</div>}
    </div>
  );
}

function Badge({ children, color = "#6d28d9", bg = "#ede9fe" }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 3, padding: "2px 8px", borderRadius: 99, fontSize: 10, fontWeight: 700, background: bg, color, letterSpacing: "0.04em" }}>
      {children}
    </span>
  );
}

// Sort icon: up arrow, down arrow, or neutral dots
function SortIcon({ col, sort }) {
  if (sort.col !== col) return <span style={{ opacity: 0.25, fontSize: 10, marginLeft: 4 }}>⇅</span>;
  return <span style={{ fontSize: 10, marginLeft: 4, color: "var(--app-purple)" }}>{sort.dir === "ASC" ? "↑" : "↓"}</span>;
}

// ─── page ────────────────────────────────────────────────────────────────────

export default function ParquetConverterPage() {
  const {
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
  } = useParquetConverter();
  const router = useRouter();
  async function analyse(which) {
    try {
      const id = await analyseInChat(which);
      if (id) router.push(`/dashboard/files-chat?file=${encodeURIComponent(id)}`);
    } catch { /* message shown under the button */ }
  }

  useEffect(() => { ensureEngine(); }, [ensureEngine]);

  return (
    <PageWrapper>
      <style>{`
        @keyframes spin { to { transform: rotate(360deg); } }
        @keyframes indeterminate { 0%{transform:translateX(-250%)} 100%{transform:translateX(650%)} }
        @keyframes fadeUp { from{opacity:0;transform:translateY(8px)} to{opacity:1;transform:translateY(0)} }
        .pq-card { animation: fadeUp 0.22s ease; }
        .pq-th:hover { background: var(--app-purple-light) !important; cursor: pointer; }
        .pq-th { user-select: none; }
        .pq-editor-grid { display: grid; grid-template-columns: 1fr; gap: 20px; align-items: start; }
        @media (min-width: 768px) { .pq-editor-grid { grid-template-columns: 300px 1fr; } }
      `}</style>
      <div style={{ maxWidth: 1400, margin: "0 auto" }}>

        {/* Header */}
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", marginBottom: 24, flexWrap: "wrap", gap: 12 }}>
          <div>
            <h1 style={{ fontSize: 24, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>Parquet Converter</h1>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "4px 0 0", lineHeight: 1.5 }}>
              Convert CSV · Excel · JSON · TSV · ZIP to Parquet · converted on the server with exact types (codes keep leading zeros, dates stay dates, every sheet)
            </p>
          </div>
          {(stage === "editor" || stage === "forging") && (
            <div style={{ display: "flex", gap: 10 }}>
              <button onClick={resetAll} style={{ height: 38, padding: "0 18px", background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 13, fontWeight: 600, color: "var(--app-text-muted)", cursor: "pointer" }}>New File</button>
              <button onClick={forgeParquet} disabled={stage === "forging" || !dbReady}
                style={{ height: 38, padding: "0 20px", background: stage === "forging" || !dbReady ? "#a78bfa" : "var(--app-purple)", color: "#fff", border: "none", borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: stage === "forging" || !dbReady ? "wait" : "pointer", opacity: stage === "forging" || !dbReady ? 0.7 : 1 }}>
                {stage === "forging" ? "Forging…" : !dbReady ? "Engine loading…" : "⚡ Forge & Export"}
              </button>
            </div>
          )}
          {stage === "viewer" && (
            <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
              <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>{currentFile.name}</span>
              <button onClick={downloadResult} style={{ height: 36, padding: "0 16px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>↓ Download</button>
              <button onClick={openValidation} style={{ height: 36, padding: "0 16px", background: "#065f46", color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>Validate</button>
              <button onClick={closeViewer} style={{ height: 36, padding: "0 16px", background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 12.5, fontWeight: 600, color: "var(--app-text-muted)", cursor: "pointer" }}>← Back</button>
            </div>
          )}
          {(stage === "validating" || stage === "validation") && (
            <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
              <span style={{ fontSize: 12, color: "var(--app-text-muted)" }}>{currentFile.name}</span>
              <button onClick={downloadResult} style={{ height: 36, padding: "0 16px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>↓ Download</button>
              <button onClick={openViewer} disabled={!dbReady} style={{ height: 36, padding: "0 16px", background: "#0f172a", color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>Open Viewer</button>
              <button onClick={() => setStage("success")} style={{ height: 36, padding: "0 16px", background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 12.5, fontWeight: 600, color: "var(--app-text-muted)", cursor: "pointer" }}>← Back</button>
            </div>
          )}
        </div>

        {dbError && (
          <div style={{ background: "#fef2f2", border: "1px solid #fecaca", borderRadius: 10, padding: "12px 16px", color: "#dc2626", marginBottom: 16, fontSize: 13 }}>
            Browser engine failed to load. Refresh to retry. Server-side conversion for large files still works.
          </div>
        )}

        {error && (
          <div role="alert" style={{ display: "flex", alignItems: "flex-start", gap: 12, background: "#fef2f2", border: "1px solid #fecaca", borderRadius: 10, padding: "12px 16px", color: "#b91c1c", marginBottom: 16, fontSize: 13, lineHeight: 1.5 }}>
            <span style={{ fontWeight: 800 }}>!</span>
            <span style={{ flex: 1 }}>{error}</span>
            <button onClick={() => setError(null)} aria-label="Dismiss" style={{ background: "none", border: "none", color: "#b91c1c", cursor: "pointer", fontSize: 15, lineHeight: 1 }}>✕</button>
          </div>
        )}

        {/* ── Upload ─────────────────────────────────────────────────── */}
        {stage === "upload" && (
          <div className="pq-card">
            <div
              onDragOver={e => { e.preventDefault(); setDragover(true); }}
              onDragLeave={() => setDragover(false)}
              onDrop={handleDrop}
              style={{ textAlign: "center", padding: "4rem 2rem", background: dragover ? "var(--app-purple-light)" : "var(--app-card)", border: `2px dashed ${dragover ? "var(--app-purple)" : "var(--app-border)"}`, borderRadius: 20, transition: "all 0.2s" }}
            >
              <input ref={fileInputRef} type="file" accept=".csv,.json,.xlsx,.xlsm,.xls,.tsv,.zip" style={{ display: "none" }} onChange={handleFileInputChange} />
              <div style={{ width: 80, height: 80, background: "var(--app-purple-light)", borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center", margin: "0 auto 1.5rem", color: "var(--app-purple)" }}>
                <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12" /></svg>
              </div>
              <h2 style={{ fontSize: 20, fontWeight: 800, marginBottom: 8, color: "var(--app-text)" }}>Drop your file here</h2>
              <p style={{ color: "var(--app-text-muted)", fontSize: 13.5, maxWidth: 480, margin: "0 auto 1.5rem", lineHeight: 1.6 }}>
                CSV · Excel · JSON · TSV · ZIP · Files under 10 MB run in your browser · Larger files are converted on the server
                (CSV, TSV, .xlsx and .zip up to {fmtLimit(limits.max_bytes)}; .xls and JSON up to {fmtLimit(limits.inmem_max_bytes)})
              </p>
              <div style={{ display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap" }}>
                <button onClick={() => fileInputRef.current?.click()} style={{ padding: "0.65rem 1.5rem", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 10, fontSize: 13.5, fontWeight: 600, cursor: "pointer" }}>Browse Files</button>
                <button onClick={loadDemoData} style={{ padding: "0.65rem 1.5rem", background: "var(--app-card)", border: "1px solid var(--app-border)", color: "var(--app-text)", borderRadius: 10, fontSize: 13.5, fontWeight: 600, cursor: "pointer" }}>Try Demo</button>
                <button onClick={() => setShowPaste(v => !v)} style={{ padding: "0.65rem 1.5rem", background: "var(--app-card)", border: "1px solid var(--app-border)", color: "var(--app-text)", borderRadius: 10, fontSize: 13.5, fontWeight: 600, cursor: "pointer" }}>Paste Raw</button>
              </div>
              {showPaste && (
                <div style={{ marginTop: 24, maxWidth: 560, marginLeft: "auto", marginRight: "auto" }}>
                  <textarea value={pasteText} onChange={e => setPasteText(e.target.value)} placeholder="Paste JSON or CSV here…"
                    style={{ width: "100%", height: 110, padding: "0.85rem 1rem", borderRadius: 10, border: "1px solid var(--app-border)", fontFamily: "monospace", fontSize: 12, marginBottom: 10, background: "var(--app-card)", color: "var(--app-text)", resize: "vertical" }} />
                  <div style={{ display: "flex", gap: 10 }}>
                    <button onClick={() => handleRawInput("csv")} style={{ flex: 1, padding: "0.6rem", background: "var(--app-card)", border: "1px solid var(--app-border)", color: "var(--app-text)", borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>Parse CSV</button>
                    <button onClick={() => handleRawInput("json")} style={{ flex: 1, padding: "0.6rem", background: "var(--app-card)", border: "1px solid var(--app-border)", color: "var(--app-text)", borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>Parse JSON</button>
                  </div>
                </div>
              )}
            </div>

            {/* History */}
            {userEmail && history.length > 0 && (
              <div style={{ marginTop: 20, background: "var(--app-card)", borderRadius: 16, border: "1px solid var(--app-border)", overflow: "hidden" }}>
                <button onClick={() => setShowHistory(v => !v)} style={{ width: "100%", display: "flex", alignItems: "center", justifyContent: "space-between", padding: "14px 18px", background: "none", border: "none", cursor: "pointer", color: "var(--app-text)" }}>
                  <span style={{ fontWeight: 700, fontSize: 13.5 }}>Your Recent Conversions</span>
                  <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                    <span style={{ fontSize: 11, color: "var(--app-text-muted)" }}>{history.length} file{history.length !== 1 ? "s" : ""}</span>
                    <span style={{ fontSize: 11, color: "var(--app-text-muted)" }}>{showHistory ? "▲" : "▼"}</span>
                  </div>
                </button>
                {showHistory && (
                  <div style={{ borderTop: "1px solid var(--app-border)" }}>
                    <div style={{ overflowX: "auto" }}>
                      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                        <thead>
                          <tr style={{ background: "var(--app-hover)" }}>
                            {["File", "Date", "Original", "Parquet", "Mode"].map(h => (
                              <th key={h} style={{ padding: "8px 16px", textAlign: h === "Original" || h === "Parquet" ? "right" : h === "Mode" ? "center" : "left", fontWeight: 600, color: "var(--app-text-muted)", whiteSpace: "nowrap" }}>{h}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {history.map((h, i) => {
                            const red = h.originalSize > 0 ? (((h.originalSize - h.parquetSize) / h.originalSize) * 100).toFixed(0) : null;
                            const d = new Date(h.date);
                            const ds = `${d.getDate()}/${d.getMonth()+1}/${d.getFullYear()} ${d.getHours()}:${String(d.getMinutes()).padStart(2,"0")}`;
                            return (
                              <tr key={h.id} style={{ borderTop: i > 0 ? "1px solid var(--app-border)" : "none" }}>
                                <td style={{ padding: "10px 16px", maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                  <div style={{ fontWeight: 600, color: "var(--app-text)" }}>{h.filename}</div>
                                  <div style={{ fontSize: 11, color: "var(--app-text-muted)" }}>{h.originalName}</div>
                                </td>
                                <td style={{ padding: "10px 16px", color: "var(--app-text-muted)", whiteSpace: "nowrap" }}>{ds}</td>
                                <td style={{ padding: "10px 16px", textAlign: "right", color: "var(--app-text)", fontVariantNumeric: "tabular-nums" }}>{formatSize(h.originalSize)}</td>
                                <td style={{ padding: "10px 16px", textAlign: "right", whiteSpace: "nowrap" }}>
                                  <span style={{ color: "var(--app-text)", fontVariantNumeric: "tabular-nums" }}>{formatSize(h.parquetSize)}</span>
                                  {red && <span style={{ marginLeft: 6, fontSize: 10, color: "#16a34a", fontWeight: 700 }}>-{red}%</span>}
                                </td>
                                <td style={{ padding: "10px 16px", textAlign: "center" }}>
                                  {h.method === "server" ? <Badge color="#0369a1" bg="#e0f2fe">Server</Badge> : <Badge color="#7c3aed" bg="#ede9fe">Browser</Badge>}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                    <div style={{ padding: "10px 18px", borderTop: "1px solid var(--app-border)", display: "flex", justifyContent: "flex-end" }}>
                      <button onClick={handleClearHistory} style={{ fontSize: 12, color: "#dc2626", background: "none", border: "none", cursor: "pointer", fontWeight: 600 }}>Clear History</button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* ── Loading ────────────────────────────────────────────────── */}
        {stage === "loading" && (
          <div className="pq-card" style={{ display: "flex", flexDirection: "column", alignItems: "center", padding: "5rem 2rem", background: "var(--app-card)", borderRadius: 20, border: "1px solid var(--app-border)" }}>
            <div style={{ marginBottom: 20 }}><Spinner size={44} /></div>
            <h2 style={{ fontSize: 18, fontWeight: 700, color: "var(--app-text)", margin: "0 0 8px" }}>Reading file…</h2>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 24px" }}>{loadingFileName}</p>
            <div style={{ width: "min(300px, 100%)", height: 6, background: "var(--app-border)", borderRadius: 99, overflow: "hidden", marginBottom: 14 }}>
              <div style={{ height: "100%", width: "40%", borderRadius: 99, background: "linear-gradient(90deg, var(--app-purple), #818cf8)", animation: "indeterminate 1.4s ease-in-out infinite" }} />
            </div>
            <div style={{ fontSize: 20, fontWeight: 800, color: "var(--app-purple)", fontVariantNumeric: "tabular-nums" }}>
              {(loadElapsed / 10).toFixed(1)}<span style={{ fontSize: 12, fontWeight: 500, color: "var(--app-text-muted)", marginLeft: 4 }}>s</span>
            </div>
          </div>
        )}

        {/* ── Uploading ─────────────────────────────────────────────── */}
        {stage === "uploading" && (
          <div className="pq-card" style={{ display: "flex", flexDirection: "column", alignItems: "center", padding: "5rem 2rem", background: "var(--app-card)", borderRadius: 20, border: "1px solid var(--app-border)" }}>
            <div style={{ marginBottom: 20 }}><Spinner size={44} /></div>
            <h2 style={{ fontSize: 18, fontWeight: 700, color: "var(--app-text)", margin: "0 0 6px" }}>Uploading to server…</h2>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 4px" }}>{currentFile.originalName}</p>
            <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: resumeNote ? "0 0 6px" : "0 0 24px" }}>{formatSize(uploadedBytes)} of {formatSize(totalUploadBytes)}</p>
            {resumeNote && <p style={{ fontSize: 12, color: "#0369a1", fontWeight: 600, margin: "0 0 24px" }}>{resumeNote}</p>}
            <div style={{ width: "min(340px, 100%)", marginBottom: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                <span style={{ fontSize: 11, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.07em" }}>Upload</span>
                <span style={{ fontSize: 13, fontWeight: 800, color: "var(--app-purple)", fontVariantNumeric: "tabular-nums" }}>{uploadProgress}%</span>
              </div>
              <div style={{ width: "100%", height: 8, background: "var(--app-border)", borderRadius: 99, overflow: "hidden" }}>
                <div style={{ height: "100%", borderRadius: 99, width: `${uploadProgress}%`, background: "linear-gradient(90deg, var(--app-purple), #818cf8)", transition: "width 0.2s" }} />
              </div>
            </div>
            <button onClick={() => { abortRef.current = true; setStage("upload"); }} style={{ marginTop: 20, padding: "0.5rem 1.4rem", background: "var(--app-hover)", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 12.5, fontWeight: 600, color: "var(--app-text-muted)", cursor: "pointer" }}>Cancel</button>
          </div>
        )}

        {/* ── Server processing ──────────────────────────────────────── */}
        {stage === "server-processing" && (
          <div className="pq-card" style={{ display: "flex", flexDirection: "column", alignItems: "center", padding: "5rem 2rem", background: "var(--app-card)", borderRadius: 20, border: "1px solid var(--app-border)" }}>
            <div style={{ marginBottom: 20 }}><Spinner size={44} color="#0369a1" /></div>
            <h2 style={{ fontSize: 18, fontWeight: 700, color: "var(--app-text)", margin: "0 0 8px" }}>Converting on server…</h2>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 20px", textAlign: "center", maxWidth: 420, lineHeight: 1.6 }}>
              {forgeStep || "Starting…"} · <Elapsed since={forgeStartedAt} /> elapsed
              <br /><span style={{ fontSize: 12 }}>You can leave this page open; a 1 GB file takes about 1–2 minutes.</span>
            </p>
            <div style={{ width: "min(340px, 100%)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                <span style={{ fontSize: 11, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.07em" }}>Conversion</span>
                <span style={{ fontSize: 13, fontWeight: 800, color: "#0369a1", fontVariantNumeric: "tabular-nums" }}>{forgeProgress}%</span>
              </div>
              <div style={{ width: "100%", height: 8, background: "var(--app-border)", borderRadius: 99, overflow: "hidden" }}>
                <div style={{ height: "100%", width: `${Math.max(forgeProgress, 2)}%`, borderRadius: 99, background: "linear-gradient(90deg, #0369a1, #38bdf8)", transition: "width 0.4s ease" }} />
              </div>
            </div>
            <button onClick={cancelServerJob} style={{ marginTop: 20, padding: "0.5rem 1.4rem", background: "var(--app-hover)", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 12.5, fontWeight: 600, color: "var(--app-text-muted)", cursor: "pointer" }}>Cancel</button>
          </div>
        )}

        {/* ── Forging ───────────────────────────────────────────────── */}
        {stage === "forging" && (
          <div className="pq-card" style={{ display: "flex", flexDirection: "column", alignItems: "center", padding: "5rem 2rem", background: "var(--app-card)", borderRadius: 20, border: "1px solid var(--app-border)" }}>
            <div style={{ marginBottom: 20 }}><Spinner size={44} /></div>
            <h2 style={{ fontSize: 18, fontWeight: 700, color: "var(--app-text)", margin: "0 0 6px" }}>Forging Parquet…</h2>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 24px" }}>{forgeStep}</p>
            <div style={{ width: "min(360px, 100%)", marginBottom: 10 }}>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                <span style={{ fontSize: 11, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.07em" }}>Progress</span>
                <span style={{ fontSize: 13, fontWeight: 800, color: "var(--app-purple)", fontVariantNumeric: "tabular-nums" }}>{forgeProgress}%</span>
              </div>
              <div style={{ width: "100%", height: 8, background: "var(--app-border)", borderRadius: 99, overflow: "hidden" }}>
                <div style={{ height: "100%", borderRadius: 99, width: `${forgeProgress}%`, background: forgeProgress === 100 ? "linear-gradient(90deg,#10b981,#059669)" : "linear-gradient(90deg,var(--app-purple),#818cf8)", transition: "width 0.35s ease" }} />
              </div>
            </div>
            <div style={{ display: "flex", gap: 6, marginTop: 18, flexWrap: "wrap", justifyContent: "center" }}>
              {[{ l: "Serialise", t: 30 }, { l: "Register", t: 50 }, { l: "Convert", t: 80 }, { l: "Validate", t: 90 }, { l: "Export", t: 100 }].map(s => {
                const done = forgeProgress >= s.t, active = !done && forgeProgress >= s.t - 30;
                return <div key={s.l} style={{ display: "flex", alignItems: "center", gap: 4, padding: "3px 10px", borderRadius: 99, fontSize: 11, fontWeight: 600, background: done ? "#dcfce7" : active ? "var(--app-purple-light)" : "var(--app-hover)", color: done ? "#16a34a" : active ? "var(--app-purple)" : "var(--app-text-muted)", transition: "all 0.3s" }}><span>{done ? "✓" : active ? "›" : "·"}</span>{s.l}</div>;
              })}
            </div>
          </div>
        )}

        {/* ── Editor ────────────────────────────────────────────────── */}
        {stage === "editor" && (
          <div className="pq-card pq-editor-grid">
            <aside>
              <div style={{ background: "linear-gradient(135deg, var(--app-purple), #4f46e5)", color: "#fff", borderRadius: 14, padding: "1.25rem 1.5rem", marginBottom: 14 }}>
                <div style={{ fontSize: 10, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.08em", opacity: 0.8, marginBottom: 4 }}>Rows Detected</div>
                <div style={{ fontSize: 28, fontWeight: 800 }}>{data.length.toLocaleString()}</div>
                <div style={{ fontSize: 11, opacity: 0.8, marginTop: 3 }}>{currentFile.parseMs < 1000 ? `${currentFile.parseMs}ms` : `${(currentFile.parseMs/1000).toFixed(1)}s`} · {schema.length} cols</div>
              </div>
              <div style={{ background: "var(--app-card)", borderRadius: 14, border: "1px solid var(--app-border)", padding: "1.25rem" }}>
                <div style={{ fontWeight: 700, fontSize: 13, color: "var(--app-text)", marginBottom: 14, paddingBottom: 12, borderBottom: "1px solid var(--app-border)" }}>Schema Editor</div>
                <div style={{ display: "flex", flexDirection: "column", gap: 10, maxHeight: 500, overflowY: "auto" }}>
                  {schema.map((s, i) => (
                    <div key={i} style={{ padding: "0.8rem", background: "var(--app-hover)", borderRadius: 10, border: "1px solid var(--app-border)" }}>
                      <label style={{ display: "block", fontSize: 9.5, fontWeight: 800, textTransform: "uppercase", color: "var(--app-text-muted)", marginBottom: 6, letterSpacing: "0.05em" }}>Col {i + 1}</label>
                      <input type="text" value={s.name} onChange={e => updateSchemaName(i, e.target.value)} style={{ width: "100%", background: "transparent", border: "none", fontWeight: 600, fontSize: 13, marginBottom: 6, outline: "none", color: "var(--app-text)" }} />
                      <select value={s.type} onChange={e => updateSchemaType(i, e.target.value)} style={{ width: "100%", padding: "0.4rem 0.6rem", borderRadius: 7, border: "1px solid var(--app-border)", fontSize: 12, background: "var(--app-card)", color: "var(--app-text)", cursor: "pointer" }}>
                        <option value="string">String</option>
                        <option value="int">Integer</option>
                        <option value="float">Decimal</option>
                        <option value="bool">Boolean</option>
                        <option value="date">Timestamp</option>
                      </select>
                    </div>
                  ))}
                </div>
              </div>
            </aside>
            <main>
              <div style={{ background: "var(--app-card)", borderRadius: 14, border: "1px solid var(--app-border)", overflow: "hidden" }}>
                <div style={{ padding: "0.85rem 1.2rem", borderBottom: "1px solid var(--app-border)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <input type="text" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search preview…" style={{ width: 240, padding: "0.5rem 0.8rem", borderRadius: 7, border: "1px solid var(--app-border)", fontSize: 12.5, outline: "none", background: "var(--app-card)", color: "var(--app-text)" }} />
                  <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", fontFamily: "monospace" }}>{currentFile.originalName}</div>
                </div>
                <div style={{ overflow: "auto", maxHeight: 520 }}>
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                    <thead><tr>{schema.map(s => <th key={s.orig} style={{ padding: "9px 12px", background: "var(--app-hover)", textAlign: "left", fontWeight: 600, color: "var(--app-text-muted)", borderBottom: "1px solid var(--app-border)", whiteSpace: "nowrap", position: "sticky", top: 0 }}>{s.name}</th>)}</tr></thead>
                    <tbody>
                      {filteredRows.slice(0, 50).map((r, i) => (
                        <tr key={i} style={{ background: i % 2 === 0 ? "transparent" : "var(--app-hover)" }}>
                          {schema.map(s => <td key={s.orig} style={{ padding: "8px 12px", borderBottom: "1px solid var(--app-border)", color: "var(--app-text)", whiteSpace: "nowrap" }}>{r[s.orig] ?? ""}</td>)}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div style={{ padding: "8px 14px", fontSize: 11, color: "var(--app-text-muted)", borderTop: "1px solid var(--app-border)" }}>
                  Showing {Math.min(50, filteredRows.length).toLocaleString()} of {filteredRows.length.toLocaleString()} rows · Edit schema then click Forge &amp; Export
                </div>
              </div>
            </main>
          </div>
        )}

        {/* ── Success ───────────────────────────────────────────────── */}
        {stage === "success" && result && (
          <div className="pq-card" style={{ textAlign: "center", padding: "3rem 1rem" }}>
            <div style={{ display: "inline-flex", alignItems: "center", gap: 8, padding: "5px 14px", background: "#dcfce7", color: "#16a34a", borderRadius: 99, fontSize: 12.5, fontWeight: 700, marginBottom: 16 }}>
              {result.isMultiSheet ? `✓ ${multiSheets?.length} Sheets Converted` : "✓ Conversion Successful"}
            </div>
            <h1 style={{ fontSize: 24, fontWeight: 800, marginBottom: 8, color: "var(--app-text)" }}>
              {result.isMultiSheet ? "All Sheets Ready" : "Parquet File Ready"}
            </h1>
            <p style={{ color: "var(--app-text-muted)", fontSize: 13.5, maxWidth: 480, margin: "0 auto 20px", lineHeight: 1.6 }}>
              {result.isMultiSheet
                ? "Each sheet downloaded as a separate .parquet file automatically."
                : result.serverMode ? (jobOutputs ? "Converted on the server (streamed, low memory)." : "Converted on the server using pandas + pyarrow.") : "Forged in-browser with DuckDB-WASM."}
              {forgeDuration && <span style={{ marginLeft: 6, color: "var(--app-purple)", fontWeight: 600 }}>{forgeDuration < 1000 ? `${forgeDuration}ms` : `${(forgeDuration/1000).toFixed(1)}s`}</span>}
            </p>

            {/* Server job: what was converted / repaired */}
            {jobInfo && (
              <div style={{ maxWidth: 560, margin: "0 auto 20px", fontSize: 12.5, color: "var(--app-text-muted)", lineHeight: 1.6 }}>
                <b style={{ color: "var(--app-text)" }}>{(jobInfo.rows || 0).toLocaleString("en-IN")}</b> rows
                {jobOutputs?.length === 1 && <> · <b style={{ color: "var(--app-text)" }}>{jobInfo.cols}</b> columns</>}
                {jobOutputs?.length > 1 && <> in <b style={{ color: "var(--app-text)" }}>{jobOutputs.length}</b> files</>}
                {(jobInfo.padded > 0 || jobInfo.joined > 0) && (
                  <div style={{ marginTop: 6, color: "#92400e" }}>
                    Repaired {(jobInfo.padded + jobInfo.joined).toLocaleString("en-IN")} broken rows
                    {jobInfo.joined > 0 && ` (${jobInfo.joined.toLocaleString("en-IN")} had the separator inside a value${Object.keys(jobInfo.joined_cols).length ? ", mostly in " + Object.keys(jobInfo.joined_cols).slice(0, 3).join(", ") : ""})`}
                    {jobInfo.padded > 0 && ` · ${jobInfo.padded.toLocaleString("en-IN")} short rows padded with blanks`}. No values were dropped.
                  </div>
                )}
                {jobInfo.skipped?.length > 0 && (
                  <div style={{ marginTop: 6 }}>Skipped inside the ZIP (not CSV/TSV/.xlsx): {jobInfo.skipped.slice(0, 6).join(", ")}{jobInfo.skipped.length > 6 ? ` +${jobInfo.skipped.length - 6} more` : ""}</div>
                )}
              </div>
            )}

            {/* Server job with several outputs (ZIP / multi-sheet .xlsx) */}
            {result.isJobMulti && jobOutputs?.length > 1 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 10, maxWidth: 620, margin: "0 auto 28px", textAlign: "left" }}>
                {jobOutputs.map((o, i) => (
                  <div key={i} style={{ display: "flex", alignItems: "center", gap: 12, padding: "14px 18px", background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, borderLeft: "3px solid #0369a1", flexWrap: "wrap" }}>
                    <div style={{ flex: "1 1 220px", minWidth: 0 }}>
                      <div style={{ fontWeight: 700, fontSize: 13.5, color: "var(--app-text)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{o.name}</div>
                      <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", marginTop: 2 }}>{(o.rows || 0).toLocaleString("en-IN")} rows · {o.cols} cols · {formatSize(o.size)}{o.source ? ` · from ${o.source}` : ""}</div>
                    </div>
                    <a href={o.url} download={o.name} style={{ flexShrink: 0, padding: "6px 14px", background: "var(--app-purple)", color: "#fff", borderRadius: 8, fontSize: 12, fontWeight: 600, textDecoration: "none" }}>↓ Download</a>
                    <SaveButton small state={saveState[i]} onClick={() => saveToMyFiles(i)} label="Save" />
                    <AnalyseButton small state={saveState["an_" + i]} onClick={() => analyse(i)} />
                  </div>
                ))}
              </div>
            )}

            {/* Multi-sheet: per-sheet cards */}
            {result.isMultiSheet && multiSheets?.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 10, maxWidth: 560, margin: "0 auto 28px", textAlign: "left" }}>
                {multiSheets.map((s, i) => (
                  <div key={i} style={{ display: "flex", alignItems: "center", gap: 14, padding: "14px 18px", background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, borderLeft: "3px solid var(--app-purple)" }}>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontWeight: 700, fontSize: 13.5, color: "var(--app-text)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s.filename}</div>
                      <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", marginTop: 2 }}>{s.rows.toLocaleString()} rows · {s.cols} cols · {formatSize(s.size)}</div>
                    </div>
                    <button onClick={() => { const a = document.createElement("a"); a.href = s.url; a.download = s.filename; document.body.appendChild(a); a.click(); document.body.removeChild(a); }}
                      style={{ flexShrink: 0, padding: "6px 14px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: "pointer" }}>
                      ↓ Download
                    </button>
                    <AnalyseButton small state={saveState["an_sheet" + i]} onClick={() => analyse("sheet" + i)} />
                  </div>
                ))}
              </div>
            )}

            {/* Single sheet stats */}
            {!result.isMultiSheet && !result.isJobMulti && (
              <div style={{ display: "flex", gap: 12, justifyContent: "center", flexWrap: "wrap", marginBottom: 32 }}>
                <Stat label="Original Size" value={formatSize(result.beforeSize)} sub={currentFile.originalName} />
                <Stat label="Parquet Size" value={formatSize(result.afterSize)} sub={`${reduction > 0 ? reduction : 0}% smaller`} color="#10b981" />
                {!result.serverMode && (
                  <Stat label="Row Integrity" value={result.isValid ? "Verified ✓" : "Check Failed ⚠"} sub={result.isValid ? `${(result.rowCount||0).toLocaleString()} rows matched` : "Count mismatch"} color={result.isValid ? "#10b981" : "#dc2626"} />
                )}
              </div>
            )}

            <div style={{ display: "flex", gap: 12, justifyContent: "center", flexWrap: "wrap" }}>
              {!result.isMultiSheet && !result.isJobMulti && (
                <button onClick={downloadResult} style={{ display: "flex", alignItems: "center", gap: 8, padding: "0.85rem 2rem", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 12, fontSize: 14, fontWeight: 700, cursor: "pointer" }}>
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3" /></svg>
                  Download {currentFile.name}
                </button>
              )}
              {!result.isMultiSheet && !result.isJobMulti && (result.url || jobOutputs?.length === 1) && (
                <AnalyseButton state={saveState[jobOutputs?.length === 1 ? "an_0" : "an_blob"]} onClick={() => analyse()} />
              )}
              {!result.isMultiSheet && result.url && (
                <button onClick={openViewer} disabled={!dbReady}
                  style={{ display: "flex", alignItems: "center", gap: 8, padding: "0.85rem 2rem", background: dbReady ? "#0f172a" : "var(--app-hover)", color: dbReady ? "#fff" : "var(--app-text-muted)", border: "none", borderRadius: 12, fontSize: 14, fontWeight: 700, cursor: dbReady ? "pointer" : "not-allowed", opacity: dbReady ? 1 : 0.6 }}>
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
                  {dbReady ? "Open in Viewer" : "Engine loading…"}
                </button>
              )}
              {!result.isMultiSheet && result.url && (
                <button onClick={openValidation} disabled={!dbReady}
                  style={{ display: "flex", alignItems: "center", gap: 8, padding: "0.85rem 2rem", background: dbReady ? "#065f46" : "var(--app-hover)", color: dbReady ? "#fff" : "var(--app-text-muted)", border: "none", borderRadius: 12, fontSize: 14, fontWeight: 700, cursor: dbReady ? "pointer" : "not-allowed", opacity: dbReady ? 1 : 0.6 }}>
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M9 12l2 2 4-4"/><path d="M21 12c0 4.97-4.03 9-9 9S3 16.97 3 12 7.03 3 12 3s9 4.03 9 9z"/></svg>
                  {dbReady ? "Validate" : "Engine loading…"}
                </button>
              )}
              {jobOutputs?.length > 0 && (
                <SaveButton state={saveState.all} onClick={() => saveToMyFiles("all")} label={jobOutputs.length > 1 ? "Save all to My Files" : "Save to My Files"} />
              )}
              <button onClick={resetAll} style={{ padding: "0.85rem 1.5rem", background: "var(--app-card)", border: "1px solid var(--app-border)", color: "var(--app-text)", borderRadius: 12, fontSize: 13.5, fontWeight: 600, cursor: "pointer" }}>Convert Another</button>
            </div>
          </div>
        )}

        {/* ── Viewer ────────────────────────────────────────────────── */}
        {stage === "viewer" && (
          <div className="pq-card">
            {/* Toolbar */}
            <div style={{ background: "var(--app-card)", borderRadius: "14px 14px 0 0", border: "1px solid var(--app-border)", borderBottom: "none", padding: "12px 16px", display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <div style={{ position: "relative", flex: "1 1 240px", maxWidth: 360 }}>
                <svg style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)", color: "var(--app-text-muted)" }} width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/></svg>
                <input
                  type="text" value={viewSearch} onChange={e => setViewSearch(e.target.value)}
                  placeholder="Search all columns…"
                  style={{ width: "100%", paddingLeft: 32, paddingRight: 12, paddingTop: "0.5rem", paddingBottom: "0.5rem", borderRadius: 8, border: "1px solid var(--app-border)", fontSize: 13, outline: "none", background: "var(--app-card)", color: "var(--app-text)" }}
                />
              </div>
              {viewSearch && (
                <button onClick={() => { setViewSearch(""); runViewQuery(0, viewSort, ""); }}
                  style={{ fontSize: 12, color: "var(--app-text-muted)", background: "none", border: "none", cursor: "pointer", padding: "4px 8px", borderRadius: 6 }}>
                  Clear ✕
                </button>
              )}
              <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 10 }}>
                {viewLoading && <Spinner size={18} />}
                <span style={{ fontSize: 12, color: "var(--app-text-muted)", fontVariantNumeric: "tabular-nums" }}>
                  {viewTotal.toLocaleString()} {viewSearch ? "matching" : ""} row{viewTotal !== 1 ? "s" : ""} · {viewCols.length} cols
                </span>
                {viewSort.col && (
                  <button onClick={() => { setViewSort({ col: null, dir: "ASC" }); runViewQuery(0, { col: null, dir: "ASC" }, viewSearch); }}
                    style={{ fontSize: 11, color: "var(--app-purple)", background: "var(--app-purple-light)", border: "none", padding: "3px 10px", borderRadius: 99, cursor: "pointer", fontWeight: 600 }}>
                    Sorted by {viewSort.col} {viewSort.dir === "ASC" ? "↑" : "↓"} · Clear
                  </button>
                )}
              </div>
            </div>

            {/* Table */}
            <div style={{ border: "1px solid var(--app-border)", borderRadius: "0 0 14px 14px", overflow: "hidden" }}>
              <div style={{ overflowX: "auto", maxHeight: "calc(100vh - 280px)", minHeight: 300 }}>
                {viewRows.length === 0 && !viewLoading ? (
                  <div style={{ padding: "4rem 2rem", textAlign: "center", color: "var(--app-text-muted)" }}>
                    {viewSearch ? `No rows match "${viewSearch}"` : "No data to show"}
                  </div>
                ) : (
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                    <thead>
                      <tr>
                        <th style={{ padding: "10px 10px", background: "var(--app-hover)", borderBottom: "1px solid var(--app-border)", textAlign: "right", fontWeight: 600, color: "var(--app-text-muted)", position: "sticky", top: 0, width: 48, fontSize: 11 }}>#</th>
                        {viewCols.map(col => (
                          <th key={col} className="pq-th" onClick={() => handleViewSort(col)}
                            style={{ padding: "10px 14px", background: viewSort.col === col ? "var(--app-purple-light)" : "var(--app-hover)", textAlign: "left", fontWeight: 600, color: viewSort.col === col ? "var(--app-purple)" : "var(--app-text-muted)", borderBottom: "1px solid var(--app-border)", whiteSpace: "nowrap", position: "sticky", top: 0 }}>
                            {col}<SortIcon col={col} sort={viewSort} />
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {viewRows.map((row, i) => (
                        <tr key={i} style={{ background: i % 2 === 0 ? "transparent" : "var(--app-hover)" }}>
                          <td style={{ padding: "7px 10px", borderBottom: "1px solid var(--app-border)", color: "var(--app-text-muted)", textAlign: "right", fontSize: 11, fontVariantNumeric: "tabular-nums" }}>
                            {(viewPage * VIEW_PAGE_SIZE + i + 1).toLocaleString()}
                          </td>
                          {viewCols.map(col => (
                            <td key={col} style={{ padding: "7px 14px", borderBottom: "1px solid var(--app-border)", color: "var(--app-text)", whiteSpace: "nowrap", maxWidth: 280, overflow: "hidden", textOverflow: "ellipsis" }}>
                              {row[col]}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>

              {/* Pagination */}
              {viewTotalPages > 1 && (
                <div style={{ padding: "10px 16px", borderTop: "1px solid var(--app-border)", display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                  <span style={{ fontSize: 12, color: "var(--app-text-muted)", fontVariantNumeric: "tabular-nums" }}>
                    Rows {(viewPage * VIEW_PAGE_SIZE + 1).toLocaleString()}–{Math.min((viewPage + 1) * VIEW_PAGE_SIZE, viewTotal).toLocaleString()} of {viewTotal.toLocaleString()}
                  </span>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <button onClick={() => handleViewPage(0)} disabled={viewPage === 0 || viewLoading}
                      style={{ padding: "4px 10px", borderRadius: 7, border: "1px solid var(--app-border)", background: "var(--app-card)", color: viewPage === 0 ? "var(--app-text-muted)" : "var(--app-text)", fontSize: 12, cursor: viewPage === 0 ? "default" : "pointer", opacity: viewPage === 0 ? 0.4 : 1 }}>«</button>
                    <button onClick={() => handleViewPage(viewPage - 1)} disabled={viewPage === 0 || viewLoading}
                      style={{ padding: "4px 12px", borderRadius: 7, border: "1px solid var(--app-border)", background: "var(--app-card)", color: viewPage === 0 ? "var(--app-text-muted)" : "var(--app-text)", fontSize: 12, cursor: viewPage === 0 ? "default" : "pointer", opacity: viewPage === 0 ? 0.4 : 1 }}>← Prev</button>
                    <span style={{ fontSize: 12, color: "var(--app-text-muted)", padding: "0 6px", fontVariantNumeric: "tabular-nums" }}>
                      Page {viewPage + 1} of {viewTotalPages}
                    </span>
                    <button onClick={() => handleViewPage(viewPage + 1)} disabled={viewPage >= viewTotalPages - 1 || viewLoading}
                      style={{ padding: "4px 12px", borderRadius: 7, border: "1px solid var(--app-border)", background: "var(--app-card)", color: viewPage >= viewTotalPages - 1 ? "var(--app-text-muted)" : "var(--app-text)", fontSize: 12, cursor: viewPage >= viewTotalPages - 1 ? "default" : "pointer", opacity: viewPage >= viewTotalPages - 1 ? 0.4 : 1 }}>Next →</button>
                    <button onClick={() => handleViewPage(viewTotalPages - 1)} disabled={viewPage >= viewTotalPages - 1 || viewLoading}
                      style={{ padding: "4px 10px", borderRadius: 7, border: "1px solid var(--app-border)", background: "var(--app-card)", color: viewPage >= viewTotalPages - 1 ? "var(--app-text-muted)" : "var(--app-text)", fontSize: 12, cursor: viewPage >= viewTotalPages - 1 ? "default" : "pointer", opacity: viewPage >= viewTotalPages - 1 ? 0.4 : 1 }}>»</button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {/* ── Validating (loading) ──────────────────────────────────── */}
        {stage === "validating" && (
          <div className="pq-card" style={{ display: "flex", flexDirection: "column", alignItems: "center", padding: "5rem 2rem", background: "var(--app-card)", borderRadius: 20, border: "1px solid var(--app-border)" }}>
            <div style={{ marginBottom: 20 }}><Spinner size={44} color="#065f46" /></div>
            <h2 style={{ fontSize: 18, fontWeight: 700, color: "var(--app-text)", margin: "0 0 8px" }}>Running validation…</h2>
            <p style={{ fontSize: 13, color: "var(--app-text-muted)", textAlign: "center", maxWidth: 320, lineHeight: 1.6 }}>
              Profiling every column using DuckDB SUMMARIZE — checking row counts, nulls, types, and value ranges.
            </p>
          </div>
        )}

        {/* ── Validation report ─────────────────────────────────────── */}
        {stage === "validation" && validationData && (() => {
          const allPassed = validationData.checks.every(c => c.pass);
          const warnCols  = validationData.cols.filter(c => c.nullPct > 0);
          return (
            <div className="pq-card">
              {/* Summary banner */}
              <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "18px 22px", background: allPassed ? "#f0fdf4" : "#fffbeb", border: `1px solid ${allPassed ? "#bbf7d0" : "#fde68a"}`, borderRadius: 14, marginBottom: 20 }}>
                <div style={{ width: 40, height: 40, borderRadius: "50%", background: allPassed ? "#16a34a" : "#d97706", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="2.5">
                    {allPassed ? <><path d="M20 6L9 17l-5-5"/></> : <><path d="M12 9v4"/><circle cx="12" cy="17" r="1" fill="#fff"/><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/></>}
                  </svg>
                </div>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 15, color: allPassed ? "#15803d" : "#92400e" }}>
                    {allPassed ? "All checks passed" : "Passed with warnings"}
                  </div>
                  <div style={{ fontSize: 12.5, color: allPassed ? "#166534" : "#78350f", marginTop: 2 }}>
                    {validationData.totalRows.toLocaleString()} rows · {validationData.cols.length} columns · {formatSize(result.afterSize)}
                    {warnCols.length > 0 && ` · ${warnCols.length} column${warnCols.length > 1 ? "s" : ""} contain nulls`}
                  </div>
                </div>
              </div>

              {/* Check list */}
              <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, marginBottom: 20, overflow: "hidden" }}>
                <div style={{ padding: "12px 18px", borderBottom: "1px solid var(--app-border)", fontWeight: 700, fontSize: 13, color: "var(--app-text)" }}>Integrity Checks</div>
                {validationData.checks.map((chk, i) => (
                  <div key={i} style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 18px", borderTop: i > 0 ? "1px solid var(--app-border)" : "none" }}>
                    <div style={{ width: 22, height: 22, borderRadius: "50%", background: chk.pass ? "#dcfce7" : "#fef3c7", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                      <span style={{ fontSize: 11, fontWeight: 800, color: chk.pass ? "#16a34a" : "#d97706" }}>{chk.pass ? "✓" : "!"}</span>
                    </div>
                    <div style={{ flex: 1 }}>
                      <div style={{ fontSize: 13, fontWeight: 600, color: "var(--app-text)" }}>{chk.label}</div>
                      <div style={{ fontSize: 11.5, color: "var(--app-text-muted)", marginTop: 1 }}>{chk.detail}</div>
                    </div>
                  </div>
                ))}
              </div>

              {/* Column profile table */}
              <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, overflow: "hidden" }}>
                <div style={{ padding: "12px 18px", borderBottom: "1px solid var(--app-border)", fontWeight: 700, fontSize: 13, color: "var(--app-text)" }}>
                  Column Profile — {validationData.cols.length} columns
                </div>
                <div style={{ overflowX: "auto" }}>
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                    <thead>
                      <tr style={{ background: "var(--app-hover)" }}>
                        {["Column", "Type", "Non-Null", "Nulls", "Null %", "Unique ≈", "Min", "Max"].map(h => (
                          <th key={h} style={{ padding: "9px 14px", textAlign: h === "Column" || h === "Type" ? "left" : "right", fontWeight: 600, color: "var(--app-text-muted)", whiteSpace: "nowrap", borderBottom: "1px solid var(--app-border)" }}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {validationData.cols.map((col, i) => {
                        const hasNulls = col.nullCount > 0;
                        return (
                          <tr key={i} style={{ borderTop: "1px solid var(--app-border)", background: hasNulls ? (col.nullPct > 20 ? "#fffbeb" : "transparent") : "transparent" }}>
                            <td style={{ padding: "9px 14px", fontWeight: 600, color: "var(--app-text)", whiteSpace: "nowrap", maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis" }}>{col.name}</td>
                            <td style={{ padding: "9px 14px", color: "var(--app-text-muted)", whiteSpace: "nowrap" }}>
                              <span style={{ display: "inline-block", padding: "1px 7px", background: "var(--app-hover)", borderRadius: 4, fontFamily: "monospace", fontSize: 11 }}>{col.type}</span>
                            </td>
                            <td style={{ padding: "9px 14px", textAlign: "right", color: "var(--app-text)", fontVariantNumeric: "tabular-nums" }}>{col.nonNull.toLocaleString()}</td>
                            <td style={{ padding: "9px 14px", textAlign: "right", fontVariantNumeric: "tabular-nums", color: hasNulls ? "#d97706" : "var(--app-text-muted)" }}>{col.nullCount.toLocaleString()}</td>
                            <td style={{ padding: "9px 14px", textAlign: "right", fontVariantNumeric: "tabular-nums" }}>
                              {col.nullPct === 0 ? (
                                <span style={{ color: "#16a34a", fontWeight: 600 }}>0%</span>
                              ) : (
                                <span style={{ color: col.nullPct > 20 ? "#dc2626" : "#d97706", fontWeight: 600 }}>{col.nullPct}%</span>
                              )}
                            </td>
                            <td style={{ padding: "9px 14px", textAlign: "right", color: "var(--app-text-muted)", fontVariantNumeric: "tabular-nums" }}>{col.unique != null ? col.unique.toLocaleString() : "—"}</td>
                            <td style={{ padding: "9px 14px", textAlign: "right", color: "var(--app-text-muted)", fontFamily: "monospace", fontSize: 11.5, maxWidth: 140, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col.min ?? "—"}</td>
                            <td style={{ padding: "9px 14px", textAlign: "right", color: "var(--app-text-muted)", fontFamily: "monospace", fontSize: 11.5, maxWidth: 140, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col.max ?? "—"}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <div style={{ padding: "9px 18px", borderTop: "1px solid var(--app-border)", fontSize: 11, color: "var(--app-text-muted)" }}>
                  Unique counts are approximate (DuckDB HyperLogLog) · Null % highlights: orange &gt;0%, red &gt;20%
                </div>
              </div>
            </div>
          );
        })()}

      </div>
    </PageWrapper>
  );
}
