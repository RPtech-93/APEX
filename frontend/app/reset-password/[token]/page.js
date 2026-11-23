"use client";
import { useState, useEffect } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

// Same-origin: /auth/* is proxied to Flask by next.config.mjs rewrites. An absolute
// http://<ip>:8005 URL was blocked as mixed content on HTTPS and needed 8005 open to the LAN.
const BACKEND = "";

export default function ResetPasswordPage() {
  const { token } = useParams();
  const router = useRouter();
  const [checking, setChecking] = useState(true);
  const [valid, setValid] = useState(false);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  const [redirectIn, setRedirectIn] = useState(4);

  useEffect(() => {
    fetch(`${BACKEND}/auth/set-password/${token}`, { credentials: "include", cache: "no-store" })
      .then(res => res.json())
      .then(data => { setValid(!!data.valid); setName(data.name || ""); })
      .catch(() => setValid(false))
      .finally(() => setChecking(false));
  }, [token]);

  useEffect(() => {
    if (!done) return;
    if (redirectIn <= 0) { router.push("/"); return; }
    const t = setTimeout(() => setRedirectIn(c => c - 1), 1000);
    return () => clearTimeout(t);
  }, [done, redirectIn]);

  async function handleSubmit(e) {
    e.preventDefault();
    setError("");
    if (password.length < 8) { setError("Password must be at least 8 characters."); return; }
    if (password !== confirm) { setError("Passwords do not match."); return; }
    setLoading(true);
    try {
      const res = await fetch(`${BACKEND}/auth/set-password/${token}`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password, confirm }),
      });
      const data = await res.json();
      if (!data.success) { setError(data.message || "Something went wrong."); setLoading(false); return; }
      setDone(true);
    } catch {
      setError("Server error. Please try again.");
    }
    setLoading(false);
  }

  const cardStyle = {width:"100%",maxWidth:380,background:"rgba(120,60,220,0.1)",backdropFilter:"blur(28px)",WebkitBackdropFilter:"blur(28px)",border:"1px solid rgba(255,255,255,0.08)",borderRadius:16,padding:"36px 32px",position:"relative",zIndex:2};
  const wrapStyle = {display:"flex",minHeight:"100vh",alignItems:"center",justifyContent:"center",background:"#0a0514",fontFamily:"'Inter',system-ui,sans-serif",position:"relative",overflow:"hidden"};

  if (checking) {
    return <div style={wrapStyle}/>;
  }

  return (
    <div style={wrapStyle}>
      <img src="/apex-logo.png" alt="" style={{position:"fixed",top:"50%",left:"50%",transform:"translate(-50%,-50%)",width:"36vw",opacity:0.42,pointerEvents:"none",mixBlendMode:"screen"}}/>
      <div style={cardStyle}>
        <div style={{position:"absolute",top:0,left:0,right:0,height:2,background:"linear-gradient(90deg,transparent,rgba(124,58,237,.8),rgba(167,139,250,.6),transparent)",borderRadius:"16px 16px 0 0"}}/>
        <div style={{display:"flex",alignItems:"center",gap:8,marginBottom:20}}>
          <img src="/apex-logo.png" style={{width:28,height:28,objectFit:"contain"}}/>
          <span style={{color:"rgba(167,139,250,.7)",fontSize:11,fontWeight:600,letterSpacing:".08em",textTransform:"uppercase"}}>Apex Platform</span>
        </div>

        {!valid ? (
          <div style={{textAlign:"center"}}>
            <div style={{fontSize:44,marginBottom:14}}>⚠️</div>
            <h2 style={{fontSize:20,fontWeight:700,color:"#fff",marginBottom:8}}>Link expired or invalid</h2>
            <p style={{fontSize:13,color:"rgba(255,255,255,0.45)",marginBottom:20}}>This reset link is no longer valid. Please request a new one.</p>
            <Link href="/forgot-password" style={{display:"inline-block",padding:"10px 22px",background:"linear-gradient(135deg,#7c3aed,#5b21b6)",color:"#fff",fontWeight:600,fontSize:13,borderRadius:10,textDecoration:"none"}}>
              Request New Link →
            </Link>
          </div>
        ) : done ? (
          <div style={{textAlign:"center"}}>
            <div style={{fontSize:44,marginBottom:14}}>✅</div>
            <h2 style={{fontSize:20,fontWeight:700,color:"#fff",marginBottom:8}}>Password updated</h2>
            <p style={{fontSize:13,color:"rgba(255,255,255,0.45)",marginBottom:16}}>Redirecting to Sign In in <b style={{color:"#a78bfa"}}>{redirectIn}s</b>…</p>
            <Link href="/" style={{color:"#a78bfa",fontWeight:500,fontSize:13,textDecoration:"none"}}>Sign In Now →</Link>
          </div>
        ) : (
          <>
            <h2 style={{fontSize:24,fontWeight:700,color:"#fff",marginBottom:6}}>{name ? `Hi ${name}` : "Set a new password"}</h2>
            <p style={{color:"rgba(255,255,255,0.45)",fontSize:13,marginBottom:24}}>Choose a new password for your account.</p>
            <form onSubmit={handleSubmit} style={{display:"flex",flexDirection:"column",gap:16}}>
              <div>
                <Label style={{fontSize:12,fontWeight:500,color:"rgba(255,255,255,0.6)"}}>New Password</Label>
                <Input type="password" placeholder="Min. 8 characters" value={password} onChange={e => setPassword(e.target.value)} style={{marginTop:6,height:42,fontSize:13,background:"rgba(255,255,255,0.07)",border:"1px solid rgba(255,255,255,0.12)",color:"#fff",borderRadius:8}} required/>
              </div>
              <div>
                <Label style={{fontSize:12,fontWeight:500,color:"rgba(255,255,255,0.6)"}}>Confirm Password</Label>
                <Input type="password" placeholder="Re-enter password" value={confirm} onChange={e => setConfirm(e.target.value)} style={{marginTop:6,height:42,fontSize:13,background:"rgba(255,255,255,0.07)",border:"1px solid rgba(255,255,255,0.12)",color:"#fff",borderRadius:8}} required/>
              </div>
              {error && <p style={{color:"#f87171",fontSize:12,background:"rgba(239,68,68,0.1)",padding:"10px 12px",borderRadius:8,border:"1px solid rgba(239,68,68,0.2)",margin:0}}>{error}</p>}
              <button type="submit" disabled={loading} style={{width:"100%",height:44,background:"linear-gradient(135deg,#7c3aed,#5b21b6)",color:"#fff",fontWeight:600,fontSize:14,border:"none",borderRadius:10,cursor:loading?"not-allowed":"pointer",opacity:loading?0.6:1,boxShadow:"0 4px 20px rgba(124,58,237,.35)"}}>
                {loading ? "Updating…" : "Update Password →"}
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  );
}
