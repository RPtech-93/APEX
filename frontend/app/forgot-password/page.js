"use client";
import { useState } from "react";
import Link from "next/link";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

// Same-origin: /auth/* is proxied to Flask by next.config.mjs rewrites. An absolute
// http://<ip>:8005 URL was blocked as mixed content on HTTPS and needed 8005 open to the LAN.
const BACKEND = "";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setLoading(true); setError("");
    if (!email.endsWith("@rptechindia.com")) {
      setError("Access restricted to @rptechindia.com only.");
      setLoading(false);
      return;
    }
    try {
      const res = await fetch(`${BACKEND}/auth/forgot-password`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      const data = await res.json();
      if (!data.success) { setError(data.message || "Something went wrong."); setLoading(false); return; }
      setSent(true);
    } catch {
      setError("Server error. Please try again.");
    }
    setLoading(false);
  }

  return (
    <div style={{display:"flex",minHeight:"100vh",alignItems:"center",justifyContent:"center",background:"#0a0514",fontFamily:"'Inter',system-ui,sans-serif",position:"relative",overflow:"hidden"}}>
      <img src="/apex-logo.png" alt="" style={{position:"fixed",top:"50%",left:"50%",transform:"translate(-50%,-50%)",width:"36vw",opacity:0.42,pointerEvents:"none",mixBlendMode:"screen"}}/>
      <div style={{width:"100%",maxWidth:380,background:"rgba(120,60,220,0.1)",backdropFilter:"blur(28px)",WebkitBackdropFilter:"blur(28px)",border:"1px solid rgba(255,255,255,0.08)",borderRadius:16,padding:"36px 32px",position:"relative",zIndex:2}}>
        <div style={{position:"absolute",top:0,left:0,right:0,height:2,background:"linear-gradient(90deg,transparent,rgba(124,58,237,.8),rgba(167,139,250,.6),transparent)",borderRadius:"16px 16px 0 0"}}/>
        <div style={{display:"flex",alignItems:"center",gap:8,marginBottom:20}}>
          <img src="/apex-logo.png" style={{width:28,height:28,objectFit:"contain"}}/>
          <span style={{color:"rgba(167,139,250,.7)",fontSize:11,fontWeight:600,letterSpacing:".08em",textTransform:"uppercase"}}>Apex Platform</span>
        </div>

        {!sent ? (
          <>
            <h2 style={{fontSize:24,fontWeight:700,color:"#fff",marginBottom:6}}>Forgot password?</h2>
            <p style={{color:"rgba(255,255,255,0.45)",fontSize:13,marginBottom:24}}>Enter your work email and we'll send you a reset link.</p>
            <form onSubmit={handleSubmit} style={{display:"flex",flexDirection:"column",gap:16}}>
              <div>
                <Label style={{fontSize:12,fontWeight:500,color:"rgba(255,255,255,0.6)"}}>Work Email</Label>
                <Input type="email" placeholder="name@rptechindia.com" value={email} onChange={e => setEmail(e.target.value)} style={{marginTop:6,height:42,fontSize:13,background:"rgba(255,255,255,0.07)",border:"1px solid rgba(255,255,255,0.12)",color:"#fff",borderRadius:8}} required/>
              </div>
              {error && <p style={{color:"#f87171",fontSize:12,background:"rgba(239,68,68,0.1)",padding:"10px 12px",borderRadius:8,border:"1px solid rgba(239,68,68,0.2)",margin:0}}>{error}</p>}
              <button type="submit" disabled={loading} style={{width:"100%",height:44,background:"linear-gradient(135deg,#7c3aed,#5b21b6)",color:"#fff",fontWeight:600,fontSize:14,border:"none",borderRadius:10,cursor:loading?"not-allowed":"pointer",opacity:loading?0.6:1,boxShadow:"0 4px 20px rgba(124,58,237,.35)"}}>
                {loading ? "Sending…" : "Send Reset Link →"}
              </button>
            </form>
          </>
        ) : (
          <div style={{textAlign:"center"}}>
            <div style={{fontSize:44,marginBottom:14}}>📩</div>
            <h2 style={{fontSize:20,fontWeight:700,color:"#fff",marginBottom:8}}>Check your inbox</h2>
            <p style={{fontSize:13,color:"rgba(255,255,255,0.45)",marginBottom:0}}>If an account exists for <b style={{color:"#a78bfa"}}>{email}</b>, a password reset link has been sent. The link expires in 24 hours.</p>
          </div>
        )}

        <p style={{marginTop:24,textAlign:"center",fontSize:12,color:"rgba(255,255,255,0.35)"}}>
          <Link href="/" style={{color:"#a78bfa",fontWeight:500,textDecoration:"none"}}>← Back to Sign In</Link>
        </p>
      </div>
    </div>
  );
}
