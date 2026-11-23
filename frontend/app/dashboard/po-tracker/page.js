"use client";
import { Icon } from "@/lib/agentUi";
import { useEffect, useCallback, useRef } from "react";
import { useSession } from "next-auth/react";
import PageWrapper from "@/components/PageWrapper";
import { usePOTracker } from "@/app/providers";

const AGING_COLORS = {"0-15 Days":{bg:"#f0fdf4",color:"#16a34a"},"16-30 Days":{bg:"#f0fdf4",color:"#16a34a"},"31-45 Days":{bg:"#fefce8",color:"#ca8a04"},"46-60 Days":{bg:"#fff7ed",color:"#ea580c"},"60+ Days (Critical)":{bg:"#fef2f2",color:"#dc2626"}};
const TF_COLORS = {"Transfer Needed":{bg:"#fef2f2",color:"#dc2626"},"Short Even with Transit":{bg:"#fff7ed",color:"#ea580c"},"Transit Covering Gap":{bg:"#fefce8",color:"#ca8a04"},"Sufficient":{bg:"#f0fdf4",color:"#16a34a"},"No Sales Data":{bg:"#f9fafb",color:"#6b7280"}};
import { useState } from "react";

function KPI({ label, value, color, sub }) {
  return (
    <div style={{ background:"var(--app-card)",borderRadius:12,padding:"16px 20px",borderTop:`3px solid ${color}`,boxShadow:"0 1px 4px rgba(0,0,0,0.06)",flex:1,minWidth:130 }}>
      <div style={{ fontSize:11,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.08em",marginBottom:6 }}>{label}</div>
      <div style={{ fontSize:22,fontWeight:800,color:"var(--app-text)" }}>{value}</div>
      {sub && <div style={{ fontSize:11,color:"var(--app-text-muted)",marginTop:2 }}>{sub}</div>}
    </div>
  );
}

function Badge({ text, bg="#f3f4f6", color="#374151" }) {
  return <span style={{ background:bg,color,borderRadius:99,padding:"2px 10px",fontSize:11,fontWeight:600,whiteSpace:"nowrap" }}>{text}</span>;
}

function BarChart({ title, data, colorFn }) {
  const total = Object.values(data).reduce((a,b)=>a+b,0);
  if (!total) return null;
  return (
    <div style={{ background:"var(--app-card)",borderRadius:12,padding:20,border:"1px solid var(--app-border)" }}>
      <div style={{ fontSize:13,fontWeight:700,color:"var(--app-text)",marginBottom:14 }}>{title}</div>
      {Object.entries(data).filter(([,v])=>v>0).map(([k,v])=>(
        <div key={k} style={{ display:"flex",alignItems:"center",gap:10,marginBottom:8 }}>
          <div style={{ width:150,fontSize:11,color:colorFn?.(k)||"#6b7280",fontWeight:600,flexShrink:0,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap" }}>{k}</div>
          <div style={{ flex:1,height:8,background:"var(--app-border)",borderRadius:4,overflow:"hidden" }}>
            <div style={{ height:"100%",width:`${(v/total)*100}%`,background:colorFn?.(k)||"#6b7280",borderRadius:4 }} />
          </div>
          <div style={{ width:32,fontSize:12,fontWeight:700,color:"var(--app-text)",textAlign:"right" }}>{v}</div>
        </div>
      ))}
    </div>
  );
}

function SummaryTab({ s }) {
  const fmt = v => Number(v||0).toLocaleString("en-IN");
  return (
    <div>
      <div style={{ display:"flex",gap:12,flexWrap:"wrap",marginBottom:16 }}>
        <KPI label="Total POs" value={s.total_pos} color="#7c3aed" />
        <KPI label="P1 Critical" value={s.p1_count} color="#dc2626" sub="Act now" />
        <KPI label="P2 Watch" value={s.p2_count} color="#d97706" />
        <KPI label="Pending Value" value={s.pending_value} color="#7c3aed" />
        <KPI label="Pending Qty" value={fmt(s.pending_qty)} color="#0d9488" sub="units" />
        <KPI label="Overall Invoiced" value={`${s.overall_invoiced_pct}%`} color="#16a34a" />
      </div>
      <div style={{ background:"var(--app-card)",borderRadius:12,padding:"16px 20px",border:"1px solid var(--app-border)",marginBottom:16 }}>
        <div style={{ fontSize:12,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.08em",marginBottom:12 }}>Billing Status</div>
        <style>{`@media(max-width:640px){.billing-divider{display:none}}`}</style>
        <div style={{ display:"flex",gap:24,flexWrap:"wrap" }}>
          <div><div style={{ fontSize:11,color:"#16a34a",fontWeight:700 }}>● Can Bill TODAY</div><div style={{ fontSize:20,fontWeight:800,color:"var(--app-text)" }}>{s.bill_today_value}</div><div style={{ fontSize:11,color:"var(--app-text-muted)" }}>{fmt(s.bill_today_qty)} units</div></div>
          <div className="billing-divider" style={{ width:1,background:"var(--app-border)",alignSelf:"stretch" }} />
          <div><div style={{ fontSize:11,color:"#16a34a",fontWeight:700 }}>● Yet to Bill</div><div style={{ fontSize:20,fontWeight:800,color:"var(--app-text)" }}>{s.yet_to_bill}</div></div>
          <div className="billing-divider" style={{ width:1,background:"var(--app-border)",alignSelf:"stretch" }} />
          <div><div style={{ fontSize:11,color:"#dc2626",fontWeight:700 }}>● Stock Not Available</div><div style={{ fontSize:20,fontWeight:800,color:"var(--app-text)" }}>{s.stock_not_avail}</div></div>
          <div className="billing-divider" style={{ width:1,background:"var(--app-border)",alignSelf:"stretch" }} />
          <div><div style={{ fontSize:11,color:"#dc2626",fontWeight:700 }}>● Expiring ≤5 Days</div><div style={{ fontSize:20,fontWeight:800,color:"var(--app-text)" }}>{s.expiring_soon}</div></div>
          <div className="billing-divider" style={{ width:1,background:"var(--app-border)",alignSelf:"stretch" }} />
          <div><div style={{ fontSize:11,color:"#991b1b",fontWeight:700 }}>● Expired POs</div><div style={{ fontSize:20,fontWeight:800,color:"var(--app-text)" }}>{s.expired}</div></div>
        </div>
      </div>
      <div style={{ display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(280px,1fr))",gap:16,marginBottom:16 }}>
        <BarChart title="Priority Breakdown" data={s.priority_counts||{}} colorFn={k=>k.startsWith("P1")?"#dc2626":k.startsWith("P2")?"#d97706":"#6b7280"} />
        <BarChart title="Aging Breakdown" data={s.aging_counts||{}} colorFn={k=>AGING_COLORS[k]?.color||"#6b7280"} />
      </div>
      {s.top_customers?.length>0 && (
        <div style={{ background:"var(--app-card)",borderRadius:12,border:"1px solid var(--app-border)",marginBottom:16,overflow:"hidden" }}>
          <div style={{ padding:"14px 20px",borderBottom:"1px solid var(--app-border)" }}>
            <div style={{ fontSize:13,fontWeight:700,color:"#16a34a" }}>● Yet to Bill — Top Customers</div>
          </div>
          <div style={{ overflowX:"auto" }}>
            <table style={{ width:"100%",borderCollapse:"collapse",fontSize:12 }}>
              <thead><tr style={{ background:"#1b5e20" }}>{["Customer","Orders","Pending Qty","Value Can Bill","Max Days"].map(h=><th key={h} style={{ padding:"8px 12px",textAlign:"left",color:"#fff",fontWeight:600,fontSize:11 }}>{h}</th>)}</tr></thead>
              <tbody>{s.top_customers.map((c,i)=>(
                <tr key={i} style={{ background:i%2===0?"var(--app-card)":"var(--app-hover)",borderBottom:"1px solid var(--app-border)" }}>
                  <td style={{ padding:"8px 12px",fontWeight:600,maxWidth:200,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap" }}>{c.customer}</td>
                  <td style={{ padding:"8px 12px",color:"var(--app-text-muted)" }}>{c.orders}</td>
                  <td style={{ padding:"8px 12px" }}>{Number(c.pending_qty).toLocaleString("en-IN")}</td>
                  <td style={{ padding:"8px 12px",fontWeight:700,color:"#16a34a" }}>{c.value_fmt}</td>
                  <td style={{ padding:"8px 12px",color:c.max_days>45?"#dc2626":c.max_days>30?"#d97706":"var(--app-text)" }}>{c.max_days}d</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </div>
      )}
      {s.top_p1?.length>0 && (
        <div style={{ background:"var(--app-card)",borderRadius:12,border:"1px solid var(--app-border)",overflow:"hidden" }}>
          <div style={{ padding:"14px 20px",borderBottom:"1px solid var(--app-border)",display:"flex",alignItems:"center",gap:8 }}>
            <span style={{ fontSize:13,fontWeight:700,color:"#dc2626" }}>● P1 — Immediate Action Required</span>
            <Badge text={s.p1_count} bg="#fef2f2" color="#dc2626" />
          </div>
          <div style={{ overflowX:"auto" }}>
            <table style={{ width:"100%",borderCollapse:"collapse",fontSize:12 }}>
              <thead><tr style={{ background:"#7f1d1d" }}>{["Plant","Customer","PO No.","Material","Pending Qty","Pending Value","Days to Expiry","Aging","Action"].map(h=><th key={h} style={{ padding:"8px 12px",textAlign:"left",color:"#fff",fontWeight:600,fontSize:11,whiteSpace:"nowrap" }}>{h}</th>)}</tr></thead>
              <tbody>{s.top_p1.map((r,i)=>(
                <tr key={i} style={{ background:i%2===0?"#fff5f5":"#fff",borderBottom:"1px solid #fecaca" }}>
                  <td style={{ padding:"8px 12px",color:"#6b7280" }}>{r["Plant"]||"—"}</td>
                  <td style={{ padding:"8px 12px",maxWidth:150,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap" }}>{r["Customer Name"]||"—"}</td>
                  <td style={{ padding:"8px 12px",fontFamily:"monospace",color:"#7c3aed",fontSize:11 }}>{r["PO No."]||"—"}</td>
                  <td style={{ padding:"8px 12px",fontFamily:"monospace",fontSize:11 }}>{r["Material"]||"—"}</td>
                  <td style={{ padding:"8px 12px",textAlign:"right",fontWeight:700,color:"#dc2626" }}>{Number(r["Pending Qty."]||0).toLocaleString("en-IN")}</td>
                  <td style={{ padding:"8px 12px",textAlign:"right" }}>₹{Number(r["Total Pending Value"]||0).toLocaleString("en-IN")}</td>
                  <td style={{ padding:"8px 12px",textAlign:"right",fontWeight:700,color:r["Days to PO Expiry"]<0?"#dc2626":r["Days to PO Expiry"]<=5?"#ea580c":"#374151" }}>{r["Days to PO Expiry"]!=null?`${r["Days to PO Expiry"]}d`:"—"}</td>
                  <td style={{ padding:"8px 12px" }}><span style={{ background:AGING_COLORS[r["Aging Bucket"]]?.bg||"#f3f4f6",color:AGING_COLORS[r["Aging Bucket"]]?.color||"#374151",borderRadius:6,padding:"2px 8px",fontSize:10 }}>{r["Aging Bucket"]||"—"}</span></td>
                  <td style={{ padding:"8px 12px",fontSize:11,whiteSpace:"nowrap" }}>{r["Action Required"]||"—"}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

function BranchTransferTab({ bt }) {
  if (!bt?.branch_summary) return <div style={{ padding:40,textAlign:"center",color:"var(--app-text-muted)" }}>No branch transfer data available.</div>;
  const fmt = v => Number(v||0).toLocaleString("en-IN");
  return (
    <div>
      <div style={{ background:"var(--app-card)",borderRadius:12,border:"1px solid var(--app-border)",overflow:"hidden",marginBottom:20 }}>
        <div style={{ padding:"14px 20px",borderBottom:"1px solid var(--app-border)" }}>
          <div style={{ fontSize:13,fontWeight:700 }}>Branch Summary</div>
        </div>
        <div style={{ overflowX:"auto" }}>
          <table style={{ width:"100%",borderCollapse:"collapse",fontSize:12 }}>
            <thead><tr style={{ background:"#2e7d32" }}>{["Branch","SKUs","Need Transfer","Short+Transit","Transit OK","Sufficient","Stock","In Transit","Total","Pred 3M","Gap"].map(h=><th key={h} style={{ padding:"8px 12px",textAlign:"left",color:"#fff",fontWeight:600,fontSize:11,whiteSpace:"nowrap" }}>{h}</th>)}</tr></thead>
            <tbody>{bt.branch_summary.map((b,i)=>{
              const nt=b.need_transfer||0;
              return <tr key={i} style={{ background:nt>0?"#fff5f5":i%2===0?"var(--app-card)":"var(--app-hover)",borderBottom:"1px solid var(--app-border)" }}>
                <td style={{ padding:"8px 12px",fontWeight:600 }}>{b["Branch Name"]||"—"}</td>
                <td style={{ padding:"8px 12px",color:"var(--app-text-muted)" }}>{b.total_skus}</td>
                <td style={{ padding:"8px 12px" }}>{nt>0?<Badge text={nt} bg="#fef2f2" color="#dc2626" />:<span style={{ color:"#16a34a" }}>0</span>}</td>
                <td style={{ padding:"8px 12px",color:b.short_transit>0?"#ea580c":"var(--app-text-muted)" }}>{b.short_transit||0}</td>
                <td style={{ padding:"8px 12px",color:"var(--app-text-muted)" }}>{b.transit_ok||0}</td>
                <td style={{ padding:"8px 12px",color:"#16a34a" }}>{b.sufficient||0}</td>
                <td style={{ padding:"8px 12px",textAlign:"right" }}>{fmt(b.stock)}</td>
                <td style={{ padding:"8px 12px",textAlign:"right" }}>{fmt(b.in_transit)}</td>
                <td style={{ padding:"8px 12px",textAlign:"right",fontWeight:600 }}>{fmt(b.total_available)}</td>
                <td style={{ padding:"8px 12px",textAlign:"right" }}>{fmt(b.predicted_3m)}</td>
                <td style={{ padding:"8px 12px",textAlign:"right",fontWeight:700,color:parseFloat(b.stock_gap||0)<0?"#dc2626":"#16a34a" }}>{fmt(b.stock_gap)}</td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      </div>
      {bt.suggestions?.length>0 && (
        <div style={{ background:"var(--app-card)",borderRadius:12,border:"1px solid var(--app-border)",overflow:"hidden" }}>
          <div style={{ padding:"14px 20px",borderBottom:"1px solid var(--app-border)" }}>
            <div style={{ fontSize:13,fontWeight:700,color:"#dc2626" }}>Transfer Suggestions</div>
          </div>
          <div style={{ overflowX:"auto" }}>
            <table style={{ width:"100%",borderCollapse:"collapse",fontSize:12 }}>
              <thead><tr style={{ background:"#b71c1c" }}>{["Material","Needy Branch","Gap","Donor Branch","Donor Stock","DOH","Suggest","After","Flag"].map(h=><th key={h} style={{ padding:"8px 12px",textAlign:"left",color:"#fff",fontWeight:600,fontSize:11,whiteSpace:"nowrap" }}>{h}</th>)}</tr></thead>
              <tbody>{bt.suggestions.map((s,i)=>{
                const tfc=TF_COLORS[s.flag]||{};
                return <tr key={i} style={{ background:i%2===0?"var(--app-card)":"var(--app-hover)",borderBottom:"1px solid var(--app-border)" }}>
                  <td style={{ padding:"8px 12px",fontFamily:"monospace",fontSize:11,color:"var(--app-purple)" }}>{s.material}</td>
                  <td style={{ padding:"8px 12px",fontWeight:600,color:"#dc2626" }}>{s.needy_branch}</td>
                  <td style={{ padding:"8px 12px",fontWeight:700,color:"#dc2626" }}>{fmt(s.needy_gap)}</td>
                  <td style={{ padding:"8px 12px",fontWeight:600,color:"#16a34a" }}>{s.donor_branch}</td>
                  <td style={{ padding:"8px 12px",textAlign:"right" }}>{fmt(s.donor_stock)}</td>
                  <td style={{ padding:"8px 12px",textAlign:"right" }}>{s.donor_doh}d</td>
                  <td style={{ padding:"8px 12px",textAlign:"right",fontWeight:700,color:"#7c3aed" }}>{fmt(s.suggest_xfer_qty)}</td>
                  <td style={{ padding:"8px 12px",textAlign:"right",color:"#16a34a" }}>{fmt(s.after_xfer)}</td>
                  <td style={{ padding:"8px 12px" }}><span style={{ background:tfc.bg,color:tfc.color,borderRadius:6,padding:"2px 8px",fontSize:10,fontWeight:600 }}>{s.flag}</span></td>
                </tr>;
              })}</tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

// ── Flexible (AI column-detection) upload — any column layout, no fixed
// PO/BOS schema. Entirely self-contained (own local state, doesn't touch
// usePOTracker()) so it can't affect the existing fixed-schema flow. ───────
const ROLE_LABELS = {
  material: "Material/SKU", plant: "Plant/Branch", customer: "Customer",
  quantity: "Quantity", date: "Date", amount: "Amount",
  po_so_number: "PO/SO No.", brand: "Brand", unrecognized: "— Unrecognized —",
};

function FlexibleUploadTab({ brands }) {
  const [file, setFile] = useState(null);
  const [brand, setBrand] = useState("");
  const [step, setStep] = useState("upload"); // upload | review | done
  const [detected, setDetected] = useState(null);
  const [roleEdits, setRoleEdits] = useState({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [report, setReport] = useState(null);
  const [downloading, setDownloading] = useState(false);
  const fileInputRef = useRef(null);

  async function detectColumns() {
    if (!file) return;
    setLoading(true); setError("");
    const fd = new FormData(); fd.append("file", file);
    try {
      const res = await fetch("/po-tracker/detect-columns", { method: "POST", credentials: "include", body: fd });
      const data = await res.json();
      if (data.error) throw new Error(data.error);
      setDetected(data); setRoleEdits(data.roles); setStep("review");
    } catch (e) { setError(e.message); }
    setLoading(false);
  }

  async function generateReport() {
    setLoading(true); setError("");
    const fd = new FormData();
    fd.append("file", file); fd.append("roles", JSON.stringify(roleEdits)); fd.append("brand", brand);
    try {
      const res = await fetch("/po-tracker/flexible-report", { method: "POST", credentials: "include", body: fd });
      const data = await res.json();
      if (data.error) throw new Error(data.error);
      setReport(data); setStep("done");
    } catch (e) { setError(e.message); }
    setLoading(false);
  }

  async function downloadReport() {
    setDownloading(true);
    try {
      const fd = new FormData();
      fd.append("file", file); fd.append("roles", JSON.stringify(roleEdits)); fd.append("brand", brand);
      const res = await fetch("/po-tracker/flexible-download", { method: "POST", credentials: "include", body: fd });
      if (!res.ok) return;
      const blob = await res.blob();
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `Flexible_Inventory_Report_${brand || "ALL"}.xlsx`; a.click();
    } finally { setDownloading(false); }
  }

  function reset() {
    setFile(null); setStep("upload"); setDetected(null); setRoleEdits({}); setReport(null); setError("");
  }

  return (
    <div style={{ background: "var(--app-card)", borderRadius: 12, border: "1px solid var(--app-border)", padding: "18px 22px" }}>
      <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "0 0 14px" }}>
        Upload ANY Excel — no fixed column format needed. AI figures out what each column means, then builds a report using live Stock/Sales/Transit data.
      </p>

      {step === "upload" && (
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end" }}>
          <div>
            <label style={{ fontSize: 11, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.07em", display: "block", marginBottom: 6 }}>Brand (for stock/sales lookup)</label>
            <select value={brand} onChange={e => setBrand(e.target.value)} style={{ height: 38, padding: "0 12px", border: "1.5px solid var(--app-border)", borderRadius: 8, fontSize: 13, background: "var(--app-card)", color: "var(--app-text)", cursor: "pointer", minWidth: 140 }}>
              <option value="">Select brand…</option>
              {brands.map(b => <option key={b.value} value={b.value}>{b.label}</option>)}
            </select>
          </div>
          <div>
            <label style={{ fontSize: 11, fontWeight: 700, color: "var(--app-text-muted)", textTransform: "uppercase", letterSpacing: "0.07em", display: "block", marginBottom: 6 }}>Excel File (any columns)</label>
            <div onClick={() => fileInputRef.current?.click()}
              style={{ height: 38, minWidth: 160, padding: "0 12px", border: "1.5px dashed var(--app-border)", borderRadius: 8, fontSize: 13, background: "var(--app-card)", color: file ? "var(--app-text)" : "var(--app-text-muted)", cursor: "pointer", display: "flex", alignItems: "center" }}>
              <input ref={fileInputRef} type="file" accept=".xlsx,.xls" onChange={e => setFile(e.target.files?.[0] || null)} style={{ display: "none" }} />
              {file ? `${file.name}` : "Choose file…"}
            </div>
          </div>
          <button onClick={detectColumns} disabled={!file || !brand || loading}
            style={{ height: 38, padding: "0 20px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: (!file || !brand || loading) ? "not-allowed" : "pointer", opacity: (!file || !brand) ? 0.6 : 1 }}>
            {loading ? "Reading columns…" : "Detect Columns"}
          </button>
        </div>
      )}

      {step === "review" && detected && (
        <div>
          <p style={{ fontSize: 13, fontWeight: 600, color: "var(--app-text)", margin: "0 0 10px" }}>
            {detected.row_count} rows found — review what AI thinks each column means (fix anything wrong):
          </p>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill,minmax(240px,1fr))", gap: 10, marginBottom: 16 }}>
            {detected.columns.map(col => (
              <div key={col} style={{ background: "var(--app-bg)", border: "1px solid var(--app-border)", borderRadius: 8, padding: "10px 12px" }}>
                <div style={{ fontSize: 12, fontWeight: 700, color: "var(--app-text)", marginBottom: 6, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col}</div>
                <select value={roleEdits[col] || "unrecognized"} onChange={e => setRoleEdits(prev => ({ ...prev, [col]: e.target.value }))}
                  style={{ width: "100%", height: 30, fontSize: 12, border: "1px solid var(--app-border)", borderRadius: 6, background: "var(--app-card)", color: "var(--app-text)" }}>
                  {detected.available_roles.map(r => <option key={r} value={r}>{ROLE_LABELS[r] || r}</option>)}
                </select>
              </div>
            ))}
          </div>
          <div style={{ display: "flex", gap: 10 }}>
            <button onClick={reset} style={{ height: 36, padding: "0 16px", background: "none", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 13, color: "var(--app-text-muted)", cursor: "pointer" }}>← Back</button>
            <button onClick={generateReport} disabled={loading}
              style={{ height: 36, padding: "0 20px", background: "var(--app-purple)", color: "#fff", border: "none", borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: loading ? "wait" : "pointer" }}>
              {loading ? "Building report… (can take a couple minutes)" : "Confirm & Generate Report"}
            </button>
          </div>
        </div>
      )}

      {step === "done" && report && (
        <div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
            <p style={{ fontSize: 13, color: "var(--app-text)", margin: 0, maxWidth: 600 }}>{report.ai_summary || "Report generated."}</p>
            <div style={{ display: "flex", gap: 8, flexShrink: 0 }}>
              <button onClick={downloadReport} disabled={downloading} style={{ height: 36, padding: "0 16px", background: "#16a34a", color: "#fff", border: "none", borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: downloading ? "wait" : "pointer" }}>
                {downloading ? "..." : "Download Excel"}
              </button>
              <button onClick={reset} style={{ height: 36, padding: "0 16px", background: "none", border: "1px solid var(--app-border)", borderRadius: 8, fontSize: 13, color: "var(--app-text-muted)", cursor: "pointer" }}>Start Over</button>
            </div>
          </div>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
            <KPI label="Rows" value={report.row_count} color="#7c3aed" />
            {report.summary.total_requested_qty != null && <KPI label="Requested Qty" value={Number(report.summary.total_requested_qty).toLocaleString("en-IN")} color="#0d9488" />}
            {report.summary.total_live_stock != null && <KPI label="Live Stock" value={Number(report.summary.total_live_stock).toLocaleString("en-IN")} color="#16a34a" />}
            {report.summary.short_rows != null && <KPI label="Short Rows" value={report.summary.short_rows} color="#dc2626" />}
          </div>
          {report.summary.enrichment_note && (
            <p style={{ fontSize: 12, color: "#d97706", marginTop: 12 }}>⚠️ {report.summary.enrichment_note}</p>
          )}
        </div>
      )}

      {error && <p style={{ color: "#dc2626", fontSize: 13, marginTop: 12 }}>⚠️ {error}</p>}
    </div>
  );
}

export default function POTrackerPage() {
  const { data: session } = useSession();
  const { poData, setPoData, poLoading, poError, poBrand, setPoBrand, poFile, setPoFile, uploadReport } = usePOTracker();
  const [mode, setMode] = useState("standard"); // standard | flexible
  const [activeTab, setActiveTab] = useState("summary");
  const [downloading, setDownloading] = useState(false);
  const [brands, setBrands] = useState([]);
  const [fileDragOver, setFileDragOver] = useState(false);
  const fileInputRef = useRef(null);

  // Load the brands this user is actually allowed to see
  useEffect(() => {
    fetch("/api/po-tracker/brands", { credentials: "include" })
      .then(r => r.json())
      .then(list => setBrands(Array.isArray(list) ? list : []))
      .catch(() => setBrands([]));
  }, [session?.user?.email]);

  // Restore from sessionStorage on mount — only if it belongs to the current user
  useEffect(() => {
    try {
      const saved = sessionStorage.getItem("po_tracker_data");
      if (saved) {
        const { data, brand, email } = JSON.parse(saved);
        if (data && email && email === session?.user?.email) {
          setPoData(data); setPoBrand(brand||"JBL");
        } else {
          sessionStorage.removeItem("po_tracker_data");
        }
      }
    } catch {}
  }, [session?.user?.email]);

  const summary = poData?.summary || null;
  const bt = poData?.branch_transfer || null;

  const handleFetch = () => uploadReport(poBrand, poFile);

  function handleFileDrop(e) {
    e.preventDefault(); setFileDragOver(false);
    const f = e.dataTransfer.files?.[0];
    if (f && /\.(xlsx|xls)$/i.test(f.name)) setPoFile(f);
  }

  const downloadExcel = async () => {
    if (!poFile) return;
    setDownloading(true);
    try {
      const form = new FormData();
      form.append("brand", poBrand);
      form.append("file", poFile);
      const res = await fetch("/api/po-tracker/upload-download", { method: "POST", credentials:"include", body: form });
      if (!res.ok) return;
      const blob = await res.blob();
      const a = document.createElement("a"); a.href=URL.createObjectURL(blob); a.download=`PO_Tracker_${poBrand}_${new Date().toISOString().split("T")[0]}.xlsx`; a.click();
    } finally { setDownloading(false); }
  };

  const TAB = (id, label) => (
    <button onClick={()=>setActiveTab(id)} style={{ padding:"8px 20px",fontSize:13,fontWeight:600,cursor:"pointer",border:"none",background:"none",color:activeTab===id?"var(--app-purple)":"var(--app-text-muted)",borderBottom:activeTab===id?"2px solid var(--app-purple)":"2px solid transparent",marginBottom:-2,transition:"all 0.15s" }}>
      {label}
    </button>
  );

  return (
    <PageWrapper>
      <div style={{ maxWidth:1400,width:"100%",margin:"0 auto" }}>
        <div style={{ display:"flex",alignItems:"flex-start",justifyContent:"space-between",marginBottom:24,flexWrap:"wrap",gap:12 }}>
          <div>
            <h1 style={{ fontSize:24,fontWeight:700,color:"var(--app-text)",margin:0 }}>PO Tracker</h1>
            <p style={{ fontSize:13,color:"var(--app-text-muted)",margin:"4px 0 0" }}>Upload a PO export · Priority management · Branch transfer analysis</p>
          </div>
          {mode === "standard" && summary && <button onClick={downloadExcel} disabled={downloading} style={{ height:38,padding:"0 20px",background:"#16a34a",color:"#fff",border:"none",borderRadius:8,fontSize:13,fontWeight:600,cursor:downloading?"wait":"pointer" }}>{downloading?"Generating...":"Download Excel"}</button>}
        </div>

        {/* Standard (fixed schema) vs Flexible (AI column-detection) mode */}
        <div style={{ display:"flex",gap:0,borderBottom:"2px solid var(--app-border)",marginBottom:20 }}>
          <button onClick={()=>setMode("standard")} style={{ padding:"8px 20px",fontSize:13,fontWeight:600,cursor:"pointer",border:"none",background:"none",color:mode==="standard"?"var(--app-purple)":"var(--app-text-muted)",borderBottom:mode==="standard"?"2px solid var(--app-purple)":"2px solid transparent",marginBottom:-2 }}>
            <span style={{ display:"inline-flex",alignItems:"center",gap:7 }}><Icon name="clipboard" size={15} />Standard PO Report</span>
          </button>
          <button onClick={()=>setMode("flexible")} style={{ padding:"8px 20px",fontSize:13,fontWeight:600,cursor:"pointer",border:"none",background:"none",color:mode==="flexible"?"var(--app-purple)":"var(--app-text-muted)",borderBottom:mode==="flexible"?"2px solid var(--app-purple)":"2px solid transparent",marginBottom:-2 }}>
            <span style={{ display:"inline-flex",alignItems:"center",gap:7 }}><Icon name="sparkles" size={15} />AI Flexible Upload</span>
          </button>
        </div>

        {mode === "flexible" ? (
          <FlexibleUploadTab brands={brands} />
        ) : (
        <>
        {/* Controls */}
        <div style={{ background:"var(--app-card)",borderRadius:12,border:"1px solid var(--app-border)",padding:"20px 24px",marginBottom:24,display:"flex",gap:16,flexWrap:"wrap",alignItems:"flex-end" }}>
          <div>
            <label style={{ fontSize:11,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.07em",display:"block",marginBottom:6 }}>Brand</label>
            <select value={poBrand} onChange={e=>setPoBrand(e.target.value)} style={{ height:38,padding:"0 12px",border:"1.5px solid var(--app-border)",borderRadius:8,fontSize:13,background:"var(--app-card)",color:"var(--app-text)",cursor:"pointer",minWidth:100 }}>
              {brands.length === 0
                ? <option value="">No brands assigned</option>
                : brands.map(b=><option key={b.value} value={b.value}>{b.label}</option>)}
            </select>
          </div>
          <div>
            <label style={{ fontSize:11,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.07em",display:"block",marginBottom:6 }}>PO Excel File</label>
            <div
              onClick={()=>fileInputRef.current?.click()}
              onDragOver={e=>{e.preventDefault();setFileDragOver(true);}}
              onDragLeave={()=>setFileDragOver(false)}
              onDrop={handleFileDrop}
              style={{ height:38,minWidth:120,padding:"0 12px",border:`1.5px dashed ${fileDragOver?"var(--app-purple)":"var(--app-border)"}`,borderRadius:8,fontSize:13,background:fileDragOver?"rgba(124,58,237,0.08)":"var(--app-card)",color:poFile?"var(--app-text)":"var(--app-text-muted)",cursor:"pointer",display:"flex",alignItems:"center",transition:"all 0.15s",whiteSpace:"nowrap",overflow:"hidden",textOverflow:"ellipsis" }}>
              <input ref={fileInputRef} type="file" accept=".xlsx,.xls" onChange={e=>setPoFile(e.target.files?.[0]||null)} style={{ display:"none" }} />
              {poFile ? `${poFile.name}` : "Drop file here or click to browse"}
            </div>
          </div>
          <button onClick={handleFetch} disabled={poLoading || !poFile} style={{ height:38,padding:"0 24px",background:"var(--app-purple)",color:"#fff",border:"none",borderRadius:8,fontSize:13,fontWeight:600,cursor:poLoading?"wait":!poFile?"not-allowed":"pointer",opacity:!poFile?0.6:1 }}>
            {poLoading ? "Processing..." : "Generate Report"}
          </button>
          {poLoading && <span style={{ fontSize:12,color:"var(--app-text-muted)",alignSelf:"center" }}>Running in background — you can switch tabs!</span>}
        </div>

        {poError && <div style={{ background:"#fef2f2",border:"1px solid #fecaca",borderRadius:10,padding:"12px 16px",color:"#dc2626",marginBottom:16,fontSize:13 }}>⚠️ {poError}</div>}

        {poLoading && !summary && (
          <div style={{ textAlign:"center",padding:60,color:"var(--app-text-muted)" }}>
            <div style={{ display:"flex",justifyContent:"center",marginBottom:12,color:"var(--pa)" }}><svg width="30" height="30" viewBox="0 0 24 24" fill="none" style={{ animation:"spin 0.9s linear infinite" }}><circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="2.5" strokeOpacity="0.2"/><path d="M12 2a10 10 0 0 1 10 10" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"/></svg></div>
            <div style={{ fontSize:14 }}>Processing uploaded PO file for {poBrand}...</div>
            <div style={{ fontSize:12,marginTop:4 }}>This may take a few seconds · Feel free to switch tabs!</div>
          </div>
        )}

        {summary && (
          <>
            {poLoading && <div style={{ background:"#fefce8",border:"1px solid #fde68a",borderRadius:8,padding:"8px 16px",marginBottom:16,fontSize:12,color:"#92400e" }}>Refreshing report in background...</div>}
            <div style={{ borderBottom:"2px solid var(--app-border)",marginBottom:20,display:"flex",gap:0 }}>
              {TAB("summary","Summary Dashboard")}
              {TAB("transfer","Branch Transfer Planner")}
            </div>
            {activeTab==="summary" && <SummaryTab s={summary} />}
            {activeTab==="transfer" && <BranchTransferTab bt={bt} />}
            <div style={{ fontSize:11,color:"var(--app-text-muted)",textAlign:"right",marginTop:16 }}>
              As of {summary.as_of} · Brand: {summary.brand} · {summary.total_pos} OPEN/PENDING POs
            </div>
          </>
        )}
        </>
        )}
      </div>
    </PageWrapper>
  );
}