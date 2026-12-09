"use client";
import { Icon } from "@/lib/agentUi";
import PageWrapper from "@/components/PageWrapper";
import { useState, useEffect } from "react";
import Link from "next/link";

const SALES_KPIS = [
  { key: "Today's Sales",     icon: "trend", prefix: "₹", suffix: " Cr" },
  { key: "Yesterday's Sales", icon: "boxes", prefix: "₹", suffix: " Cr" },
  { key: "YTD",               icon: "star", prefix: "₹", suffix: " Cr" },
  { key: "QTD",               icon: "calendar", prefix: "₹", suffix: " Cr" },
];

function getPeriodKPIs() {
  const M = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  const now = new Date();
  const cm = now.getMonth(), cy = now.getFullYear();
  const pm = cm === 0 ? 11 : cm - 1;
  const py = cm === 0 ? cy - 1 : cy;
  return [
    { key:`${M[cm]} ${cy}`,   icon:"calendar", prefix:"₹", suffix:" Cr" },
    { key:`${M[cm]} ${cy-1}`, icon:"calendar", prefix:"₹", suffix:" Cr" },
    { key:`${M[pm]} ${py}`,   icon:"calendar", prefix:"₹", suffix:" Cr" },
    { key:`${M[pm]} ${py-1}`, icon:"calendar", prefix:"₹", suffix:" Cr" },
  ];
}

function KPICard({ icon, label, value, loading }) {
  return (
    <div style={{ background:"rgba(255,255,255,0.07)", borderRadius:14, padding:"clamp(14px, 4vw, 24px)", border:"1px solid rgba(255,255,255,0.1)", flex:"1 1 140px", boxShadow:"none", minWidth:0, containerType:"inline-size" }}
      onMouseEnter={e=>{e.currentTarget.style.transform="translateY(-2px)";e.currentTarget.style.boxShadow="0 4px 16px rgba(0,0,0,0.08)"}}
      onMouseLeave={e=>{e.currentTarget.style.transform="translateY(0)";e.currentTarget.style.boxShadow="0 1px 8px rgba(0,0,0,0.04)"}}>
      <div style={{ display:"flex", marginBottom:12, color:"var(--pa)" }}><Icon name={icon} size={20} /></div>
      {loading
        ? <div style={{ height:36, width:100, background:"rgba(255,255,255,0.07)", borderRadius:8, animation:"pulse 1.5s ease-in-out infinite" }} />
        : <p title={value ?? undefined} style={{ fontSize:"clamp(16px, 13cqi, 28px)", fontWeight:700, color:"#fff", margin:"0 0 6px", whiteSpace:"nowrap", overflow:"hidden", textOverflow:"ellipsis" }}>{value ?? "--"}</p>}
      <p style={{ fontSize:11, color:"rgba(255,255,255,0.6)", textTransform:"uppercase", letterSpacing:"0.08em", margin:0, fontWeight:600 }}>{label}</p>
    </div>
  );
}

function SectionLabel({ children }) {
  return <p style={{ fontSize:11, fontWeight:700, letterSpacing:"0.1em", color:"rgba(255,255,255,0.6)", textTransform:"uppercase", marginBottom:14, marginTop:28 }}>{children}</p>;
}

function RankedList({ items, loading, color="#0d9488" }) {
  if (loading) return (
    <div style={{ display:"flex", flexDirection:"column", gap:10 }}>
      {[1,2,3,4,5].map(i=><div key={i} style={{ height:40, background:"rgba(255,255,255,0.07)", borderRadius:8, animation:"pulse 1.5s ease-in-out infinite" }} />)}
    </div>
  );
  if (!items?.length) return <p style={{ color:"rgba(255,255,255,0.6)", fontSize:13 }}>No data available</p>;
  const max = Math.max(...items.map(i=>i.value), 1);
  return (
    <div style={{ display:"flex", flexDirection:"column", gap:10 }}>
      {items.map((item,idx)=>(
        <div key={idx}>
          <div style={{ display:"flex", justifyContent:"space-between", marginBottom:4, gap:8 }}>
            <span style={{ fontSize:13, color:"#fff", fontWeight:500, overflow:"hidden", textOverflow:"ellipsis", whiteSpace:"nowrap", maxWidth:"70%" }}>
              <span style={{ color:"rgba(255,255,255,0.6)", marginRight:8, fontSize:11 }}>#{idx+1}</span>{item.name}
            </span>
            <span style={{ fontSize:13, fontWeight:700, color, whiteSpace:"nowrap" }}>₹{item.value.toLocaleString()} Cr</span>
          </div>
          <div style={{ background:"rgba(255,255,255,0.08)", borderRadius:4, height:5, overflow:"hidden" }}>
            <div style={{ width:`${(item.value/max)*100}%`, height:"100%", background:color, borderRadius:4, transition:"width 0.6s ease" }} />
          </div>
        </div>
      ))}
    </div>
  );
}

function ListCard({ title, icon, items, loading, color }) {
  return (
    <div style={{ background:"rgba(255,255,255,0.07)", borderRadius:14, padding:"20px 24px", border:"1px solid rgba(255,255,255,0.1)", flex:"1 1 260px", boxShadow:"none", minWidth:0 }}>
      <div style={{ display:"flex", alignItems:"center", gap:8, marginBottom:16 }}>
        <span style={{ display:"flex", color }}><Icon name={icon} size={17} /></span>
        <span style={{ fontSize:13, fontWeight:700, color:"#fff", textTransform:"uppercase", letterSpacing:"0.06em" }}>{title}</span>
        <span style={{ marginLeft:"auto", fontSize:11, color:"rgba(255,255,255,0.6)", fontWeight:500 }}>MTD</span>
      </div>
      <RankedList items={items} loading={loading} color={color} />
    </div>
  );
}

export default function SalesPage() {
  const [cells, setCells] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [lastUpdated, setLastUpdated] = useState(null);
  const PERIOD_KPIS = getPeriodKPIs();

  async function fetchCells() {
    try {
      const res = await fetch("/api/sales/cells", { credentials:"include" });
      const data = await res.json().catch(()=>({}));
      if (data && data.access_denied) {
        // no Sales access, or "assigned brands only" with no brand yet (Admin → All Users → Access)
        setCells({}); setError(data.message || "You don't have access to Sales Intelligence.");
      } else if (data && typeof data === "object") {
        setCells(data); setLastUpdated(new Date()); setError("");
      } else { setError("Could not load sales data."); }
    } catch { setError("Backend offline."); }
    finally { setLoading(false); }
  }

  useEffect(() => { fetchCells(); const t = setInterval(fetchCells, 5*60*1000); return ()=>clearInterval(t); }, []);

  function getKPIValue(k) {
    const val = cells[k.key];
    if (val === undefined || val === null) return "--";
    return `${k.prefix}${Number(val).toLocaleString()}${k.suffix}`;
  }

  return (
    <PageWrapper>
      <div style={{ fontFamily:"system-ui, sans-serif", containerType:"inline-size" }}>
        <style>{`@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.4}}
          .kpi-grid{display:grid;gap:16px;grid-template-columns:repeat(2,minmax(0,1fr))}
          @container (min-width:640px){.kpi-grid{grid-template-columns:repeat(4,minmax(0,1fr))}}`}</style>
        <div style={{ display:"flex", alignItems:"center", justifyContent:"space-between", flexWrap:"wrap", gap:12, marginBottom:28 }}>
          <div style={{ minWidth:0 }}>
            <h1 style={{ fontSize:22, fontWeight:700, color:"#fff", margin:0 }}>Sales Intelligence</h1>
            <p style={{ fontSize:13, color:"rgba(255,255,255,0.6)", margin:"4px 0 0" }}>Live SAP HANA data{lastUpdated&&` · Updated ${lastUpdated.toLocaleTimeString()}`}</p>
          </div>
          <div style={{ display:"flex", alignItems:"center", gap:10, flexWrap:"wrap" }}>
            <Link href="/dashboard/sap-chat" title="Ask SAP sales data in chat — sales, customers, outstanding & overdue"
              style={{ height:36, padding:"0 16px", display:"inline-flex", alignItems:"center", gap:8, background:"rgba(255,255,255,0.08)", color:"#fff", border:"1px solid rgba(255,255,255,0.25)", borderRadius:8, fontSize:13, fontWeight:600, textDecoration:"none", flexShrink:0 }}>
              <Icon name="sparkles" size={15} /> Sales Agent – SAP Data
            </Link>
            <button onClick={()=>{setLoading(true);fetchCells();}} style={{ height:36, padding:"0 16px", background:"linear-gradient(135deg,var(--pa),var(--pa-dd))", color:"#fff", border:"none", borderRadius:8, fontSize:13, fontWeight:500, cursor:"pointer", flexShrink:0 }}>↻ Refresh</button>
          </div>
        </div>

        {error && <div style={{ background:"#fef2f2", border:"1px solid #fecaca", borderRadius:8, padding:"10px 16px", marginBottom:20, fontSize:13, color:"#ef4444" }}>{error}</div>}

        <SectionLabel>Sales Intelligence</SectionLabel>
        <div className="kpi-grid">
          {SALES_KPIS.map(k=><KPICard key={k.key} icon={k.icon} label={k.key} loading={loading} value={getKPIValue(k)} />)}
        </div>

        <SectionLabel>Period Comparison</SectionLabel>
        <div className="kpi-grid">
          {PERIOD_KPIS.map(k=><KPICard key={k.key} icon={k.icon} label={k.key} loading={loading} value={getKPIValue(k)} />)}
        </div>

        <SectionLabel>Brand & Customer Leaders</SectionLabel>
        <div style={{ display:"flex", gap:16, flexWrap:"wrap" }}>
          <ListCard title="Top Brands" icon="trophy" items={cells.top_brands} loading={loading} color="#0d9488" />
          <ListCard title="Top Customers" icon="users" items={cells.top_customers} loading={loading} color="#38bdf8" />
        </div>

        <SectionLabel>Region & Product Mix</SectionLabel>
        <div style={{ display:"flex", gap:16, flexWrap:"wrap", marginBottom:32 }}>
          <ListCard title="Region Performance" icon="pin" items={cells.region_performance} loading={loading} color="#f59e0b" />
          <ListCard title="Top Products" icon="boxes" items={cells.top_products} loading={loading} color="#ec4899" />
        </div>
      </div>
    </PageWrapper>
  );
}
