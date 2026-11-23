"use client";
import { Icon } from "@/lib/agentUi";
import { useState, useRef, useEffect, useCallback } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import PageWrapper from "@/components/PageWrapper";

// ── shared utils ──────────────────────────────────────────────────────────────
const FILE_ACCEPT = ".pdf,.docx,.doc,.txt,.md,.log,.csv,.tsv,.xlsx,.xls,.json,.parquet,.pptx,.ppt,.zip";

function formatSize(b) {
  if (!b) return "0 B";
  const k = 1024, s = ["B","KB","MB","GB"];
  const i = Math.floor(Math.log(b)/Math.log(k));
  return parseFloat((b/Math.pow(k,i)).toFixed(1)) + " " + s[i];
}
function formatDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getDate()}/${d.getMonth()+1}/${d.getFullYear()}`;
}

const PROJECT_COLORS = [
  "#8b5cf6","#3b82f6","var(--pa)","#f59e0b","#ef4444","#ec4899","#14b8a6","#6366f1",
];
function hexAlpha(hex, a) {
  const r=parseInt(hex.slice(1,3),16), g=parseInt(hex.slice(3,5),16), b=parseInt(hex.slice(5,7),16);
  return `rgba(${r},${g},${b},${a})`;
}

function Spinner({ size=20, color="var(--app-purple)" }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" style={{animation:"mf-spin 0.8s linear infinite"}}>
      <circle cx="12" cy="12" r="10" stroke={color} strokeWidth="2.5" strokeOpacity="0.2"/>
      <path d="M12 2a10 10 0 0 1 10 10" stroke={color} strokeWidth="2.5" strokeLinecap="round"/>
    </svg>
  );
}

function TypeBadge({ type, ext, storedAs }) {
  const isP = storedAs==="parquet";
  return (
    <span style={{padding:"2px 8px",borderRadius:99,fontSize:10,fontWeight:700,
      background: isP?"#ede9fe":type==="tabular"?"#e0f2fe":"var(--pa-pale)",
      color: isP?"#7c3aed":type==="tabular"?"#0369a1":"var(--pa-ddd)",letterSpacing:"0.04em",flexShrink:0}}>
      {isP?"Parquet":ext?.replace(".","").toUpperCase()||"DOC"}
    </span>
  );
}

// ── My Files tab ──────────────────────────────────────────────────────────────
function MyFilesTab() {
  const { data: session } = useSession();
  const [files,      setFiles]      = useState([]);
  const [loading,    setLoading]    = useState(true);
  const [uploading,  setUploading]  = useState(false);
  const [uploadPct,  setUploadPct]  = useState(null);
  const [uploadQueue, setUploadQueue] = useState(null); // {current, total} while a multi-file batch runs
  const [dragover,   setDragover]   = useState(false);
  const [error,      setError]      = useState("");
  const [deletingId, setDeletingId] = useState(null);
  const fileInput = useRef(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await fetch("/api/filehub/list", { credentials:"include" });
      const d = await r.json();
      setFiles(d.files||[]);
    } catch { setFiles([]); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  async function uploadFile(file) {
    setError(""); setUploadPct(0);
    const fd = new FormData(); fd.append("file", file);
    try {
      const xhr = new XMLHttpRequest();
      await new Promise((resolve, reject) => {
        xhr.upload.onprogress = e => { if (e.lengthComputable) setUploadPct(Math.round(e.loaded/e.total*100)); };
        xhr.onload = () => {
          try { const d=JSON.parse(xhr.responseText); d.ok?resolve(d):reject(new Error(d.error||"Failed")); }
          catch { reject(new Error("Bad response")); }
        };
        xhr.onerror = () => reject(new Error("Network error"));
        xhr.open("POST","/api/filehub/upload"); xhr.send(fd);
      });
    } finally { setUploadPct(null); }
  }

  // Uploads run ONE AT A TIME — firing every file in a multi-select batch at
  // once used to flood the small shared backend worker pool and made the
  // shared progress bar jump between files, which looked like it had frozen.
  async function uploadFiles(fileList) {
    const list = Array.from(fileList || []);
    if (!list.length) return;
    setUploading(true); setError("");
    for (let i = 0; i < list.length; i++) {
      setUploadQueue({ current: i + 1, total: list.length, name: list[i].name });
      try { await uploadFile(list[i]); }
      catch (e) { setError(prev => prev ? `${prev}; ${list[i].name}: ${e.message}` : `${list[i].name}: ${e.message}`); }
    }
    setUploadQueue(null); setUploading(false);
    await load();
  }

  async function deleteFile(id) {
    setDeletingId(id);
    try {
      await fetch(`/api/filehub/${id}`, { method:"DELETE", credentials:"include" });
      setFiles(prev => prev.filter(f => f.id!==id));
    } catch { setError("Delete failed"); }
    finally { setDeletingId(null); }
  }

  async function downloadFile(f) {
    try {
      const hdrs = {}; if (session?.user?.email) hdrs["X-User-Email"] = session.user.email;
      const r = await fetch(`/api/filehub/${f.id}/download`, { credentials:"include", headers: hdrs });
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a"); a.href = url; a.download = f.original_name; a.click();
      URL.revokeObjectURL(url);
    } catch { setError("Download failed"); }
  }

  const total = files.reduce((a,f)=>a+(f.stored_size||0),0);

  return (
    <div>
      {/* Toolbar */}
      <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",marginBottom:16,flexWrap:"wrap",gap:10}}>
        <p style={{fontSize:13,color:"var(--app-text-muted)",margin:0}}>
          {files.length} file{files.length!==1?"s":""} · {formatSize(total)} stored
        </p>
        <button onClick={()=>fileInput.current?.click()} disabled={uploading}
          style={{height:36,padding:"0 18px",background:"var(--app-purple)",color:"#fff",border:"none",borderRadius:9,fontSize:13,fontWeight:600,cursor:uploading?"wait":"pointer",opacity:uploading?0.7:1,display:"flex",alignItems:"center",gap:7}}>
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/></svg>
          Upload File
        </button>
        <input ref={fileInput} type="file" accept={FILE_ACCEPT} multiple style={{display:"none"}} onChange={e=>{uploadFiles(e.target.files);e.target.value="";}}/>
      </div>

      {error && (
        <div style={{background:"#fef2f2",border:"1px solid #fecaca",borderRadius:10,padding:"10px 16px",color:"#dc2626",fontSize:13,marginBottom:14,display:"flex",justifyContent:"space-between"}}>
          {error}<button onClick={()=>setError("")} style={{background:"none",border:"none",cursor:"pointer",color:"#dc2626",fontWeight:700}}>✕</button>
        </div>
      )}

      {uploading && uploadPct!==null && (() => {
        // Byte transfer can finish (100%) long before the server is done —
        // large spreadsheets/PDFs still need to convert/OCR after that point.
        // Without this, the bar sat at "100%" doing nothing and looked frozen.
        const processing = uploadPct >= 100;
        const label = uploadQueue && uploadQueue.total>1
          ? `${processing?"Processing":"Uploading"} ${uploadQueue.current} of ${uploadQueue.total} — ${uploadQueue.name}`
          : (processing ? "Processing…" : "Uploading…");
        return (
          <div style={{background:"var(--app-card)",border:"1px solid var(--app-border)",borderRadius:12,padding:"12px 16px",marginBottom:14}}>
            <div style={{display:"flex",justifyContent:"space-between",marginBottom:7}}>
              <span style={{fontSize:13,fontWeight:600,color:"var(--app-text)"}}>{label}</span>
              <span style={{fontSize:13,fontWeight:700,color:"var(--app-purple)"}}>{processing?"":`${uploadPct}%`}</span>
            </div>
            <div style={{height:5,background:"var(--app-border)",borderRadius:99,overflow:"hidden"}}>
              <div style={{height:"100%",width: processing?"100%":`${uploadPct}%`,background:"linear-gradient(90deg,var(--app-purple),#818cf8)",borderRadius:99,transition:"width 0.2s",
                animation: processing ? "mf-pulse 1.3s ease-in-out infinite" : "none"}}/>
            </div>
            {processing && <p style={{fontSize:11,color:"var(--app-text-muted)",margin:"7px 0 0"}}>Large files can take a while to convert — this is still working, not stuck.</p>}
          </div>
        );
      })()}

      {/* Drop zone */}
      <div onDragOver={e=>{e.preventDefault();setDragover(true);}} onDragLeave={()=>setDragover(false)}
        onDrop={e=>{e.preventDefault();setDragover(false);uploadFiles(e.dataTransfer.files);}}
        onClick={()=>!uploading&&fileInput.current?.click()}
        style={{border:`2px dashed ${dragover?"var(--app-purple)":"var(--app-border)"}`,borderRadius:14,padding:"22px",textAlign:"center",background:dragover?"var(--app-purple-light)":"transparent",cursor:uploading?"wait":"pointer",transition:"all 0.18s",marginBottom:18}}>
        <p style={{fontSize:13,fontWeight:600,color:"var(--app-text)",margin:"0 0 3px"}}>Drop files here or click to browse</p>
        <p style={{fontSize:12,color:"var(--app-text-muted)",margin:0}}>PDF · DOCX · TXT · CSV · Excel · JSON · Parquet · max 200 MB</p>
      </div>

      {/* File list */}
      {loading ? (
        <div style={{textAlign:"center",padding:"3rem",color:"var(--app-text-muted)"}}><Spinner/></div>
      ) : files.length===0 ? (
        <div style={{textAlign:"center",padding:"3rem",color:"var(--app-text-muted)",background:"var(--app-card)",borderRadius:14,border:"1px solid var(--app-border)"}}>
          <div style={{display:"flex",justifyContent:"center",color:"var(--pa)",marginBottom:10}}><Icon name="folder" size={34} strokeWidth={1.5}/></div>
          <p style={{fontSize:14,fontWeight:600,margin:"0 0 4px",color:"var(--app-text)"}}>No files yet</p>
          <p style={{fontSize:12,margin:0}}>Upload documents to query them with AI in chat.</p>
        </div>
      ) : (
        <div style={{background:"var(--app-card)",border:"1px solid var(--app-border)",borderRadius:14,overflow:"hidden"}}>
          {/* Desktop/tablet: table. Hidden below 640px in favor of the card list. */}
          <div className="mf-table-wrap" style={{overflowX:"auto"}}>
            <table style={{width:"100%",borderCollapse:"collapse",fontSize:13}}>
              <thead>
                <tr style={{background:"var(--app-hover)"}}>
                  {["File","Type","Original","Stored","Rows","Uploaded",""].map((h,i)=>(
                    <th key={i} style={{padding:"9px 14px",textAlign:i>=2&&i<=4?"right":"left",fontWeight:600,color:"var(--app-text-muted)",whiteSpace:"nowrap",borderBottom:"1px solid var(--app-border)",fontSize:11,textTransform:"uppercase",letterSpacing:"0.05em"}}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {files.map((f,i)=>{
                  const red = f.original_size>0&&f.stored_size<f.original_size ? Math.round((f.original_size-f.stored_size)/f.original_size*100) : 0;
                  return (
                    <tr key={f.id} style={{borderTop:i>0?"1px solid var(--app-border)":"none"}}>
                      <td style={{padding:"11px 14px",maxWidth:240}}>
                        <div style={{fontWeight:600,color:"var(--app-text)",overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>{f.original_name}</div>
                        {f.stored_as==="parquet"&&<div style={{fontSize:10,color:"var(--app-purple)",marginTop:1}}>Converted to Parquet</div>}
                      </td>
                      <td style={{padding:"11px 14px"}}><TypeBadge type={f.type} ext={f.ext} storedAs={f.stored_as}/></td>
                      <td style={{padding:"11px 14px",textAlign:"right",color:"var(--app-text-muted)",fontVariantNumeric:"tabular-nums",whiteSpace:"nowrap"}}>{formatSize(f.original_size)}</td>
                      <td style={{padding:"11px 14px",textAlign:"right",whiteSpace:"nowrap"}}>
                        <span style={{color:"var(--app-text)",fontVariantNumeric:"tabular-nums"}}>{formatSize(f.stored_size)}</span>
                        {red>0&&<span style={{marginLeft:4,fontSize:10,color:"#16a34a",fontWeight:700}}>-{red}%</span>}
                      </td>
                      <td style={{padding:"11px 14px",textAlign:"right",color:"var(--app-text-muted)",whiteSpace:"nowrap"}}>{f.rows?`${Number(f.rows).toLocaleString()} × ${f.cols}`:"—"}</td>
                      <td style={{padding:"11px 14px",color:"var(--app-text-muted)",whiteSpace:"nowrap",fontSize:12}}>{formatDate(f.created)}</td>
                      <td style={{padding:"11px 10px",textAlign:"right",whiteSpace:"nowrap"}}>
                        <button onClick={()=>downloadFile(f)} title="Download"
                          style={{width:28,height:28,border:"1px solid var(--app-border)",borderRadius:7,background:"none",color:"var(--app-text-muted)",cursor:"pointer",fontSize:13,display:"inline-flex",alignItems:"center",justifyContent:"center",marginRight:6}}>
                          ↓
                        </button>
                        <button onClick={()=>deleteFile(f.id)} disabled={deletingId===f.id}
                          style={{width:28,height:28,border:"1px solid var(--app-border)",borderRadius:7,background:"none",color:"var(--app-text-muted)",cursor:"pointer",fontSize:13,display:"inline-flex",alignItems:"center",justifyContent:"center"}}>
                          {deletingId===f.id?<Spinner size={11}/>:"✕"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Mobile: stacked cards instead of a horizontally-scrolling table —
              shown only below 640px (see .mf-card-list rule), bigger tap targets. */}
          <div className="mf-card-list">
            {files.map((f,i)=>{
              const red = f.original_size>0&&f.stored_size<f.original_size ? Math.round((f.original_size-f.stored_size)/f.original_size*100) : 0;
              return (
                <div key={f.id} style={{padding:"12px 14px",borderTop:i>0?"1px solid var(--app-border)":"none"}}>
                  <div style={{display:"flex",alignItems:"flex-start",justifyContent:"space-between",gap:10}}>
                    <div style={{minWidth:0,flex:1}}>
                      <div style={{fontWeight:600,color:"var(--app-text)",overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap",fontSize:14}}>{f.original_name}</div>
                      <div style={{display:"flex",alignItems:"center",gap:6,marginTop:5,flexWrap:"wrap"}}>
                        <TypeBadge type={f.type} ext={f.ext} storedAs={f.stored_as}/>
                        <span style={{fontSize:11,color:"var(--app-text-muted)"}}>{formatSize(f.stored_size)}</span>
                        {red>0&&<span style={{fontSize:10,color:"#16a34a",fontWeight:700}}>-{red}%</span>}
                        {f.rows ? <span style={{fontSize:11,color:"var(--app-text-muted)"}}>· {Number(f.rows).toLocaleString()} × {f.cols}</span> : null}
                      </div>
                      <div style={{fontSize:11,color:"var(--app-text-muted)",marginTop:3}}>{formatDate(f.created)}{f.stored_as==="parquet" ? " · Converted to Parquet" : ""}</div>
                    </div>
                    <div style={{display:"flex",gap:8,flexShrink:0}}>
                      <button onClick={()=>downloadFile(f)} title="Download"
                        style={{width:38,height:38,border:"1px solid var(--app-border)",borderRadius:9,background:"none",color:"var(--app-text-muted)",cursor:"pointer",fontSize:15,display:"inline-flex",alignItems:"center",justifyContent:"center"}}>
                        ↓
                      </button>
                      <button onClick={()=>deleteFile(f.id)} disabled={deletingId===f.id}
                        style={{width:38,height:38,border:"1px solid var(--app-border)",borderRadius:9,background:"none",color:"var(--app-text-muted)",cursor:"pointer",fontSize:15,display:"inline-flex",alignItems:"center",justifyContent:"center"}}>
                        {deletingId===f.id?<Spinner size={13}/>:"✕"}
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          <div style={{padding:"8px 16px",borderTop:"1px solid var(--app-border)",fontSize:11,color:"var(--app-text-muted)",display:"flex",justifyContent:"space-between",flexWrap:"wrap",gap:"2px 12px"}}>
            <span style={{whiteSpace:"nowrap"}}>{files.length} file{files.length!==1?"s":""} · {formatSize(total)}</span>
            <span style={{whiteSpace:"nowrap"}}>Tabular files auto-converted to Parquet</span>
          </div>
        </div>
      )}

      <div style={{marginTop:18,padding:"12px 16px",background:"rgba(var(--pa-rgb),0.08)",border:"1px solid rgba(var(--pa-rgb),0.25)",borderRadius:12,display:"flex",gap:10}}>
        <span style={{display:"flex",color:"var(--pa)",flexShrink:0,marginTop:1}}><Icon name="bulb" size={16}/></span>
        <div style={{fontSize:12,color:"rgba(236,253,245,0.8)",lineHeight:1.6}}>
          <strong>Tip:</strong> Go to <strong>APEX AI Chat → My Files</strong> tab to ask questions about any uploaded file.
        </div>
      </div>
    </div>
  );
}

// ── Projects tab ──────────────────────────────────────────────────────────────
function ProjectsTab() {
  const router = useRouter();
  const { data: session } = useSession();
  const [projects,   setProjects]   = useState([]);
  const [loading,    setLoading]    = useState(true);
  const [showForm,   setShowForm]   = useState(false);
  const [creating,   setCreating]   = useState(false);
  const [form,       setForm]       = useState({ name:"", description:"", color:"#8b5cf6" });
  const [deletingId, setDeletingId] = useState(null);
  const [error,      setError]      = useState("");

  const load = useCallback(async () => {
    if (!session?.user?.email) return;
    setLoading(true);
    try {
      const r = await fetch("/api/projects", { credentials:"include", headers:{"X-User-Email": session.user.email} });
      const d = await r.json();
      setProjects(d.projects||[]);
    } catch { setProjects([]); }
    finally { setLoading(false); }
  }, [session]);
  useEffect(() => { load(); }, [load]);

  async function createProject(e) {
    e.preventDefault();
    if (!form.name.trim()) return;
    setCreating(true); setError("");
    try {
      const hdrs = { "Content-Type": "application/json" };
      if (session?.user?.email) hdrs["X-User-Email"] = session.user.email;
      const res  = await fetch("/api/projects", { method:"POST", credentials:"include", headers: hdrs, body:JSON.stringify(form) });
      const data = await res.json();
      if (!data.ok) { setError(data.error||"Failed"); return; }
      setShowForm(false);
      setForm({ name:"", description:"", color:"#8b5cf6" });
      router.push(`/dashboard/projects/${data.project.id}`);
    } catch { setError("Network error"); }
    finally { setCreating(false); }
  }

  async function deleteProject(pid, e) {
    e.stopPropagation();
    if (!confirm("Delete this project and all its files?")) return;
    setDeletingId(pid);
    const emailHeaders = session?.user?.email ? { "X-User-Email": session.user.email } : {};
    try {
      await fetch(`/api/projects/${pid}`, { method:"DELETE", credentials:"include", headers: emailHeaders });
      setProjects(prev => prev.filter(p => p.id!==pid));
    } catch { setError("Delete failed"); }
    finally { setDeletingId(null); }
  }

  return (
    <div>
      {/* Toolbar */}
      <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",marginBottom:16,flexWrap:"wrap",gap:10}}>
        <p style={{fontSize:13,color:"var(--app-text-muted)",margin:0}}>
          {projects.length} project{projects.length!==1?"s":""} · Named AI workspaces with files
        </p>
        <button onClick={()=>{setShowForm(true);setError("");}}
          style={{height:36,padding:"0 18px",background:"var(--app-purple)",color:"#fff",border:"none",borderRadius:9,fontSize:13,fontWeight:600,cursor:"pointer",display:"flex",alignItems:"center",gap:7}}>
          + New Project
        </button>
      </div>

      {error && (
        <div style={{background:"#fef2f2",border:"1px solid #fecaca",borderRadius:10,padding:"10px 16px",color:"#dc2626",fontSize:13,marginBottom:14,display:"flex",justifyContent:"space-between"}}>
          {error}<button onClick={()=>setError("")} style={{background:"none",border:"none",cursor:"pointer",color:"#dc2626",fontWeight:700}}>✕</button>
        </div>
      )}

      {/* Create Project modal */}
      {showForm && (
        <div style={{position:"fixed",inset:0,background:"rgba(0,0,0,0.45)",zIndex:1000,display:"flex",alignItems:"center",justifyContent:"center",padding:20}}
          onClick={e=>{ if(e.target===e.currentTarget) setShowForm(false); }}>
          <div className="mf-modal" style={{background:"var(--app-card)",border:"1px solid var(--app-border)",borderRadius:18,padding:"26px 26px 22px",width:"100%",maxWidth:420,boxShadow:"0 20px 60px rgba(0,0,0,0.25)"}}>
            <h2 style={{margin:"0 0 20px",fontSize:16,fontWeight:700,color:"var(--app-text)"}}>Create Project</h2>
            <form onSubmit={createProject}>
              <label style={{fontSize:11,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.06em",display:"block",marginBottom:5}}>Name *</label>
              <input value={form.name} onChange={e=>setForm(p=>({...p,name:e.target.value}))} placeholder="e.g. Q3 Sales Analysis" maxLength={60} autoFocus required
                style={{width:"100%",padding:"9px 12px",borderRadius:9,border:"1px solid var(--app-border)",background:"var(--app-bg)",color:"var(--app-text)",fontSize:13,boxSizing:"border-box",outline:"none",marginBottom:12}}/>
              <label style={{fontSize:11,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.06em",display:"block",marginBottom:5}}>Description</label>
              <input value={form.description} onChange={e=>setForm(p=>({...p,description:e.target.value}))} placeholder="Optional" maxLength={120}
                style={{width:"100%",padding:"9px 12px",borderRadius:9,border:"1px solid var(--app-border)",background:"var(--app-bg)",color:"var(--app-text)",fontSize:13,boxSizing:"border-box",outline:"none",marginBottom:12}}/>
              <label style={{fontSize:11,fontWeight:700,color:"var(--app-text-muted)",textTransform:"uppercase",letterSpacing:"0.06em",display:"block",marginBottom:8}}>Color</label>
              <div style={{display:"flex",gap:8,flexWrap:"wrap",marginBottom:20}}>
                {PROJECT_COLORS.map(c=>(
                  <button key={c} type="button" onClick={()=>setForm(p=>({...p,color:c}))}
                    style={{width:28,height:28,borderRadius:"50%",background:c,border:form.color===c?"3px solid var(--app-text)":"3px solid transparent",cursor:"pointer",transition:"transform 0.15s",flexShrink:0}}/>
                ))}
              </div>
              <div style={{display:"flex",gap:10}}>
                <button type="button" onClick={()=>setShowForm(false)}
                  style={{flex:1,height:38,borderRadius:9,border:"1px solid var(--app-border)",background:"none",color:"var(--app-text-muted)",fontSize:13,cursor:"pointer"}}>
                  Cancel
                </button>
                <button type="submit" disabled={creating||!form.name.trim()}
                  style={{flex:2,height:38,borderRadius:9,border:"none",background:form.color,color:"#fff",fontSize:13,fontWeight:600,cursor:creating?"wait":"pointer",opacity:creating?0.7:1}}>
                  {creating?"Creating…":"Create Project"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Project list */}
      {loading ? (
        <div style={{textAlign:"center",padding:"3rem",color:"var(--app-text-muted)"}}><Spinner/></div>
      ) : projects.length===0 ? (
        <div style={{textAlign:"center",padding:"3rem 2rem",background:"var(--app-card)",border:"2px dashed var(--app-border)",borderRadius:16}}>
          <div style={{display:"flex",justifyContent:"center",color:"var(--pa)",marginBottom:12}}><Icon name="folder" size={38} strokeWidth={1.5}/></div>
          <p style={{fontSize:15,fontWeight:700,margin:"0 0 6px",color:"var(--app-text)"}}>No projects yet</p>
          <p style={{fontSize:13,margin:"0 0 18px",color:"var(--app-text-muted)"}}>Create a project to organise files and chat with AI — like Claude's Projects.</p>
          <button onClick={()=>setShowForm(true)} style={{height:36,padding:"0 20px",background:"var(--app-purple)",color:"#fff",border:"none",borderRadius:9,fontSize:13,fontWeight:600,cursor:"pointer"}}>
            + Create first project
          </button>
        </div>
      ) : (
        <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fill,minmax(260px,1fr))",gap:14}}>
          {projects.map(p=>(
            <div key={p.id} onClick={()=>router.push(`/dashboard/projects/${p.id}`)}
              style={{background:"var(--app-card)",border:"1px solid var(--app-border)",borderRadius:14,padding:"18px 18px 14px",cursor:"pointer",position:"relative",overflow:"hidden",transition:"transform 0.18s,box-shadow 0.18s"}}
              onMouseEnter={e=>{e.currentTarget.style.transform="translateY(-2px)";e.currentTarget.style.boxShadow="0 8px 24px rgba(0,0,0,0.1)";}}
              onMouseLeave={e=>{e.currentTarget.style.transform="";e.currentTarget.style.boxShadow="";}}>
              <div style={{position:"absolute",top:0,left:0,right:0,height:3,background:p.color||"#8b5cf6"}}/>
              <div style={{display:"flex",alignItems:"flex-start",justifyContent:"space-between",gap:8,marginTop:4}}>
                <div style={{display:"flex",alignItems:"center",gap:10,minWidth:0}}>
                  <div style={{width:38,height:38,borderRadius:11,background:hexAlpha(p.color||"#8b5cf6",0.15),display:"flex",alignItems:"center",justifyContent:"center",flexShrink:0}}>
                    <span style={{display:"flex",color:p.color||"var(--pa)"}}><Icon name="folder" size={18}/></span>
                  </div>
                  <div style={{minWidth:0}}>
                    <div style={{fontWeight:700,fontSize:14,color:"var(--app-text)",overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>{p.name}</div>
                    {p.description&&<div style={{fontSize:11.5,color:"var(--app-text-muted)",overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap",marginTop:1}}>{p.description}</div>}
                  </div>
                </div>
                <button onClick={e=>deleteProject(p.id,e)} disabled={deletingId===p.id}
                  style={{width:26,height:26,border:"1px solid var(--app-border)",borderRadius:7,background:"none",color:"var(--app-text-muted)",cursor:"pointer",fontSize:12,display:"flex",alignItems:"center",justifyContent:"center",flexShrink:0}}>
                  {deletingId===p.id?<Spinner size={10}/>:"✕"}
                </button>
              </div>
              <div style={{display:"flex",gap:10,marginTop:14,paddingTop:10,borderTop:"1px solid var(--app-border)",alignItems:"center"}}>
                <span style={{fontSize:12,color:"var(--app-text-muted)",fontWeight:500,display:"inline-flex",alignItems:"center",gap:4}}><Icon name="file" size={13}/>{p.file_count??0} file{(p.file_count??0)!==1?"s":""}</span>
                <span style={{color:"var(--app-border)"}}>·</span>
                <span style={{fontSize:12,color:"var(--app-text-muted)"}}>{formatDate(p.created)}</span>
                <span style={{marginLeft:"auto",fontSize:12,color:p.color||"#8b5cf6",fontWeight:600}}>Open →</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Main page ─────────────────────────────────────────────────────────────────
export default function MyFilesPage() {
  const [tab, setTab] = useState("files"); // "files" | "projects"

  return (
    <PageWrapper>
      <style>{`
        @keyframes mf-spin{to{transform:rotate(360deg)}}
        @keyframes mf-fade{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
        @keyframes mf-pulse{0%,100%{opacity:1}50%{opacity:0.45}}
        .mf-card-list{display:none}
        @media(max-width:640px){
          .mf-modal{padding:20px!important;width:calc(100vw - 32px)!important;max-width:none!important;}
          .mf-tab-bar{width:100%!important;overflow-x:auto!important;}
          .mf-page-wrap{padding:16px!important;}
          .mf-table-wrap{display:none!important;}
          .mf-card-list{display:block!important;}
        }
      `}</style>

      <div className="mf-page-wrap" style={{maxWidth:1100,width:"100%",boxSizing:"border-box",margin:"0 auto",animation:"mf-fade 0.22s ease",padding:"0 16px"}}>

        {/* Header */}
        <div style={{marginBottom:22}}>
          <h1 style={{fontSize:22,fontWeight:700,color:"var(--app-text)",margin:"0 0 4px"}}>My Files</h1>
          <p style={{fontSize:13,color:"var(--app-text-muted)",margin:0}}>Personal storage — files, projects, and AI-powered search</p>
        </div>

        {/* Tab switcher */}
        <div className="mf-tab-bar" style={{display:"flex",gap:4,marginBottom:24,background:"var(--app-card)",border:"1px solid var(--app-border)",borderRadius:12,padding:4,width:"fit-content",maxWidth:"100%",overflowX:"auto"}}>
          {[
            { id:"files",    label:"My Files",    icon:"folder", desc:"Personal documents" },
            { id:"projects", label:"My Projects", icon:"grid",   desc:"AI workspaces" },
          ].map(t=>(
            <button key={t.id} onClick={()=>setTab(t.id)}
              style={{padding:"8px 20px",borderRadius:9,border:"none",background:tab===t.id?"var(--app-purple)":"none",color:tab===t.id?"#fff":"var(--app-text-muted)",fontSize:13,fontWeight:600,cursor:"pointer",transition:"all 0.15s",whiteSpace:"nowrap",display:"inline-flex",alignItems:"center",gap:7}}>
              <Icon name={t.icon} size={15}/>{t.label}
            </button>
          ))}
        </div>

        {/* Tab content */}
        <div key={tab} style={{animation:"mf-fade 0.18s ease"}}>
          {tab==="files" ? <MyFilesTab/> : <ProjectsTab/>}
        </div>

      </div>
    </PageWrapper>
  );
}
