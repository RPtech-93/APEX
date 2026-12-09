"use client";
import { useState, useEffect, Suspense } from "react";
import { signIn, useSession } from "next-auth/react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

// Same-origin: /auth/* is proxied to Flask by next.config.mjs rewrites. An absolute
// http://<ip>:8005 URL was blocked as mixed content on HTTPS and needed 8005 open to the LAN.
const BACKEND = "";

const VIDEO_SRC =
  "https://d8j0ntlcm91z4.cloudfront.net/user_38xzZboKViGWJOttwIXH07lWA1P/hf_20260315_073750_51473149-4350-4920-ae24-c8214286f323.mp4";

const features = [
  { icon: "🤖", title: "AI Assistant", sub: "Natural language queries" },
  { icon: "📊", title: "Live Analytics", sub: "SAP HANA real-time data" },
  { icon: "🗂️", title: "Workspace", sub: "Collaboration across teams" },
];

// Shared field styling for all auth inputs
const INPUT_CLS = "mt-1.5 h-[42px] rounded-lg border border-white/14 bg-white/8 text-[13px] text-white";
const LABEL_CLS = "text-[12px] font-medium text-white/60";
const ERROR_CLS = "rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2.5 text-[12px] text-[#f87171]";

function HomePageInner() {
  const router = useRouter();
  const { data: session, status } = useSession();
  const [panel, setPanel] = useState(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [regPassword, setRegPassword] = useState("");
  const [regConfirm, setRegConfirm] = useState("");
  const [registerStep, setRegisterStep] = useState("form");
  const [successCount, setSuccessCount] = useState(5);
  const [signInCountdown, setSignInCountdown] = useState(null);
  const taglines = ["Where Rashi meets AI", "RP Tech's Edge, powered by AI"];
  const [taglineIdx, setTaglineIdx] = useState(0);
  const [taglineFade, setTaglineFade] = useState(true);
  const [hoverFeat, setHoverFeat] = useState(null);   // feature pill under the mouse -> "sign in first" bubble
  const [loginToast, setLoginToast] = useState(null); // clicked feature -> short toast with a Sign In button

  useEffect(() => {
    if (!loginToast) return;
    const t = setTimeout(() => setLoginToast(null), 3500);
    return () => clearTimeout(t);
  }, [loginToast]);

  useEffect(() => { if (status === "authenticated") router.push("/dashboard/universe"); }, [status]);

  useEffect(() => {
    const interval = setInterval(() => {
      setTaglineFade(false);
      setTimeout(() => { setTaglineIdx(i => (i + 1) % taglines.length); setTaglineFade(true); }, 400);
    }, 3200);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    if (registerStep !== "success") return;
    if (successCount <= 0) { openPanel("signin"); return; }
    const t = setTimeout(() => setSuccessCount(c => c - 1), 1000);
    return () => clearTimeout(t);
  }, [registerStep, successCount]);
  useEffect(() => {
    if (!loading) { setSignInCountdown(null); return; }
    setSignInCountdown(12);
    const iv = setInterval(() => setSignInCountdown(c => (c && c > 0 ? c - 1 : 0)), 1000);
    return () => clearInterval(iv);
  }, [loading]);

  function openPanel(type) {
    setError(""); setEmail(""); setPassword(""); setName("");
    setRegPassword(""); setRegConfirm("");
    setRegisterStep("form"); setSuccessCount(5);
    setPanel(type);
  }

  async function handleSignIn(e) {
    e.preventDefault(); setLoading(true); setError("");
    if (!email.endsWith("@rptechindia.com")) { setError("Access restricted to @rptechindia.com only."); setLoading(false); return; }
    const result = await signIn("credentials", { redirect: false, email, password });
    if (!result || result.error) { setError(result?.error || "Invalid email or password."); setLoading(false); return; }
    router.push("/dashboard/universe"); setLoading(false);
  }

  async function handleRegister(e) {
    e.preventDefault(); setLoading(true); setError("");
    if (!email.endsWith("@rptechindia.com")) { setError("Only @rptechindia.com emails allowed."); setLoading(false); return; }
    if (!name.trim()) { setError("Name is required."); setLoading(false); return; }
    if (regPassword.length < 8) { setError("Password must be at least 8 characters."); setLoading(false); return; }
    if (regPassword !== regConfirm) { setError("Passwords do not match."); setLoading(false); return; }
    try {
      const res = await fetch(`/auth/signup/direct`, {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, name, password: regPassword }),
      });
      const data = await res.json();
      if (!data.success) { setError(data.message); setLoading(false); return; }
      setRegisterStep("success"); setSuccessCount(5);
    } catch { setError("Server error. Please try again."); }
    setLoading(false);
  }

  if (status === "loading") return <div className="flex min-h-[100dvh] items-center justify-center bg-black" />;

  return (
    <>
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600&family=Source+Serif+4:ital@1&display=swap');

        @keyframes fadeUp { from{opacity:0;transform:translateY(24px)} to{opacity:1;transform:translateY(0)} }
        @keyframes slideIn { from{opacity:0;transform:translateX(60px)} to{opacity:1;transform:translateX(0)} }
        @keyframes scaleIn { from{opacity:0;transform:scale(.85)} to{opacity:1;transform:scale(1)} }
        @keyframes pulseDot { 0%,100%{opacity:1;transform:scale(1)} 50%{opacity:.5;transform:scale(.75)} }
        .fu{animation:fadeUp .7s ease both} .fu2{animation:fadeUp .7s .15s ease both} .fu3{animation:fadeUp .7s .3s ease both}
        .tl-fade{transition:opacity .4s ease,transform .4s ease} .tl-in{opacity:1;transform:translateY(0)} .tl-out{opacity:0;transform:translateY(-8px)}
        .si{animation:slideIn .5s cubic-bezier(.22,.68,0,1.2) both}
        .bp{width:100%;height:44px;background:linear-gradient(135deg,#10b981,#047857);color:#fff;font-weight:600;font-size:14px;border:none;border-radius:10px;cursor:pointer;box-shadow:0 4px 20px rgba(16,185,129,.35);transition:all .2s}
        .bp:hover{box-shadow:0 6px 28px rgba(16,185,129,.55);transform:translateY(-1px)} .bp:disabled{opacity:0.6;cursor:not-allowed;transform:none}

        .font-serif-em { font-family: 'Source Serif 4', serif; }
        @keyframes tipIn { from{opacity:0;transform:translate(-50%,-4px)} to{opacity:1;transform:translate(-50%,0)} }
        .login-tip{animation:tipIn .18s ease both}
        @keyframes toastIn { from{opacity:0;transform:translate(-50%,16px)} to{opacity:1;transform:translate(-50%,0)} }
        .login-toast{animation:toastIn .3s ease both}

        .liquid-glass {
          background: rgba(255,255,255,0.01);
          background-blend-mode: luminosity;
          backdrop-filter: blur(4px);
          -webkit-backdrop-filter: blur(4px);
          border: none;
          box-shadow: inset 0 1px 1px rgba(255,255,255,0.1);
          position: relative;
          overflow: hidden;
        }
        .liquid-glass::before {
          content: "";
          position: absolute; inset: 0; border-radius: inherit; padding: 1.4px;
          background: linear-gradient(180deg, rgba(255,255,255,0.45) 0%, rgba(255,255,255,0.15) 20%, transparent 40%, transparent 60%, rgba(255,255,255,0.15) 80%, rgba(255,255,255,0.45) 100%);
          -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
          -webkit-mask-composite: xor; mask-composite: exclude;
          pointer-events: none;
        }

        .liquid-glass-strong {
          background: rgba(255,255,255,0.01);
          background-blend-mode: luminosity;
          backdrop-filter: blur(50px);
          -webkit-backdrop-filter: blur(50px);
          border: none;
          box-shadow: 4px 4px 4px rgba(0,0,0,0.05), inset 0 1px 1px rgba(255,255,255,0.15);
          position: relative;
          overflow: hidden;
        }
        .liquid-glass-strong::before {
          content: "";
          position: absolute; inset: 0; border-radius: inherit; padding: 1.4px;
          background: linear-gradient(180deg, rgba(255,255,255,0.5) 0%, rgba(255,255,255,0.2) 20%, transparent 40%, transparent 60%, rgba(255,255,255,0.2) 80%, rgba(255,255,255,0.5) 100%);
          -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
          -webkit-mask-composite: xor; mask-composite: exclude;
          pointer-events: none;
        }
      `}</style>

      <div className="relative min-h-[100dvh] overflow-hidden bg-black font-[Poppins,sans-serif]">

        {/* VIDEO BACKGROUND */}
        <video
          src={VIDEO_SRC}
          autoPlay muted loop playsInline
          className="fixed inset-0 z-0 h-full w-full object-cover"
        />

        {!panel && (
          <div className="relative z-[2] flex min-h-[100dvh] flex-col lg:flex-row">
            {/* LEFT: hero card */}
            <div className="relative w-full p-3 sm:p-5 lg:w-[54%]">
              <div className="liquid-glass-strong flex h-full flex-col justify-between rounded-[28px] px-5 py-7 sm:px-10 lg:min-h-[calc(100dvh-40px)]">

                {/* spacer top */}
                <div className="h-2" />

                {/* HERO */}
                <div className="text-center">
                  <div className="fu mb-3.5 flex items-center justify-center gap-2.5">
                    <span className="text-[11px] font-medium uppercase tracking-[.14em] text-white/50">Business data, crystal clear.</span>
                  </div>

                  <h1 className="fu2 mb-3 text-[56px] font-semibold leading-[0.95] tracking-[-0.04em] text-white sm:text-[72px] lg:text-[96px]">
                    APEX
                  </h1>
                  <h2 className="fu2 mb-7 text-[19px] font-normal leading-[1.2] tracking-[-0.01em] text-white/70 sm:text-[22px] lg:text-[26px]">
                    Powering the <span className="font-serif-em italic text-white/85">clarity of enterprise AI</span>
                  </h2>

                  <div className="fu3 mb-6 flex flex-col justify-center gap-3 sm:flex-row">
                    <button
                      onClick={() => openPanel("signin")}
                      className="liquid-glass-strong w-full cursor-pointer rounded-full px-8 py-3.5 text-[14px] font-medium text-white transition-transform hover:scale-105 sm:w-auto"
                    >
                      Sign In →
                    </button>
                    <button
                      onClick={() => openPanel("register")}
                      className="liquid-glass w-full cursor-pointer rounded-full px-7 py-3.5 text-[14px] font-medium text-white/85 transition-transform hover:scale-105 sm:w-auto"
                    >
                      Create Account
                    </button>
                  </div>

                  <div className="fu3 mb-4.5 flex h-6 items-center justify-center gap-2">
                    <p className={`tl-fade ${taglineFade ? "tl-in" : "tl-out"} text-[14px] font-normal italic text-white/70`}>
                      "{taglines[taglineIdx]}"
                    </p>
                  </div>

                  <div className="fu3 flex flex-wrap justify-center gap-2.5">
                    {features.map(f => (
                      <span key={f.title} className="relative inline-flex"
                        onMouseEnter={() => setHoverFeat(f.title)} onMouseLeave={() => setHoverFeat(null)}>
                        <button type="button"
                          onClick={() => setLoginToast({ id: Date.now(), title: f.title })}
                          className="liquid-glass inline-flex cursor-pointer items-center gap-1.5 rounded-full px-[18px] py-[9px] text-[12px] text-white/85 transition-transform hover:scale-105">
                          <span>{f.icon}</span>{f.title}
                        </button>
                        {hoverFeat === f.title && (
                          <span role="tooltip" className="login-tip pointer-events-none absolute top-full left-1/2 z-10 mt-2 whitespace-nowrap rounded-lg border border-white/15 bg-black/80 px-3 py-1.5 text-[11px] text-white/90 shadow-lg">
                            🔒 Please sign in first
                          </span>
                        )}
                      </span>
                    ))}
                  </div>
                </div>

                {/* BOTTOM QUOTE */}
                <div className="text-center">
                  <p className="mb-3 text-[11px] uppercase tracking-[.2em] text-white/40">Business Intelligence</p>
                  <p className="mb-2.5 text-[18px] text-white">
                    We imagined an enterprise with <span className="font-serif-em italic text-white/80">no blind spots.</span>
                  </p>
                  <div className="mb-4 flex items-center justify-center gap-3.5">
                    <span className="h-px w-8 bg-white/25" />
                    <span className="text-[11px] tracking-[.18em] text-white/40">RP TECH INDIA</span>
                    <span className="h-px w-8 bg-white/25" />
                  </div>
                  <p className="text-[11px] text-white/25">© 2026 RP Tech India Ltd. · APEX Platform</p>
                </div>
              </div>
            </div>

            {/* RIGHT: crisp video column — purely decorative badge, no content, so hidden on small screens */}
            <div className="relative hidden p-5 lg:block lg:w-[46%]">
              <div className="liquid-glass absolute right-9 bottom-9">
                <div className="rounded-full px-[18px] py-[9px] text-[11px] uppercase tracking-[.08em] text-white/75">
                  Real-time enterprise intelligence
                </div>
              </div>
            </div>
          </div>
        )}

        {/* "Sign in first" toast when a feature pill is clicked */}
        {loginToast && !panel && (
          <div key={loginToast.id} role="status" className="login-toast fixed bottom-6 left-1/2 z-30 flex items-center gap-3 rounded-xl border border-white/15 bg-black/85 px-4 py-3 text-[13px] text-white shadow-2xl backdrop-blur">
            <span>🔒 Please sign in first to use <b className="font-semibold">{loginToast.title}</b>.</span>
            <button type="button" onClick={() => { setLoginToast(null); openPanel("signin"); }}
              className="cursor-pointer rounded-full bg-emerald-600 px-3 py-1 text-[12px] font-medium text-white hover:bg-emerald-500">
              Sign In
            </button>
          </div>
        )}

        {/* FULL-SCREEN AUTH OVERLAY */}
        {panel && (
          <div className="si fixed inset-0 z-20 flex items-center justify-center overflow-y-auto p-4 sm:p-6">
            <div className="liquid-glass-strong relative w-full max-w-[440px] rounded-[24px] p-7 sm:rounded-[28px] sm:p-11">
              <button
                onClick={() => setPanel(null)}
                aria-label="Close"
                className="absolute top-5 right-5 flex h-8 w-8 cursor-pointer items-center justify-center rounded-full bg-white/8 text-[15px] text-white/70 transition-colors hover:bg-white/16"
              >✕</button>

              {panel === "signin" && (
                <>
                  <h2 className="mb-1.5 text-[26px] font-medium text-white">Welcome back</h2>
                  <p className="mb-7 text-[13px] text-white/50">Sign in with your RP Tech credentials.</p>
                  <form onSubmit={handleSignIn} className="flex flex-col gap-4">
                    <div>
                      <Label className={LABEL_CLS}>Work Email</Label>
                      <Input type="email" placeholder="name@rptechindia.com" value={email} onChange={e => setEmail(e.target.value)} className={INPUT_CLS} required/>
                    </div>
                    <div>
                      <div className="flex items-center justify-between">
                        <Label className={LABEL_CLS}>Password</Label>
                        <Link href="/forgot-password" className="text-[11.5px] font-medium text-white/70 no-underline">Forgot password?</Link>
                      </div>
                      <Input type="password" placeholder="••••••••" value={password} onChange={e => setPassword(e.target.value)} className={INPUT_CLS} required/>
                    </div>
                    {error && <p className={ERROR_CLS}>{error}</p>}
                    <button type="submit" className="bp flex items-center justify-center gap-2" disabled={loading}>{loading ? (<><span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" /><span>{signInCountdown > 0 ? `Signing in… (${signInCountdown}s)` : "Signing in…"}</span></>) : "Sign In →"}</button>
                  </form>
                  <p className="mt-5.5 text-center text-[12px] text-white/40">
                    No account? <span className="cursor-pointer font-medium text-white/85" onClick={() => openPanel("register")}>Create one</span>
                  </p>
                </>
              )}

              {panel === "register" && registerStep === "form" && (
                <>
                  <h2 className="mb-1.5 text-[26px] font-medium text-white">Create account</h2>
                  <p className="mb-6 text-[13px] text-white/50">Use your <span className="font-medium text-white/85">@rptechindia.com</span> email.</p>
                  <form onSubmit={handleRegister} className="flex flex-col gap-3.5">
                    <div>
                      <Label className={LABEL_CLS}>Full Name</Label>
                      <Input type="text" placeholder="Your name" value={name} onChange={e => setName(e.target.value)} className={INPUT_CLS} required/>
                    </div>
                    <div>
                      <Label className={LABEL_CLS}>Work Email</Label>
                      <Input type="email" placeholder="name@rptechindia.com" value={email} onChange={e => setEmail(e.target.value)} className={INPUT_CLS} required/>
                    </div>
                    <div>
                      <Label className={LABEL_CLS}>Password</Label>
                      <Input type="password" placeholder="Min. 8 characters" value={regPassword} onChange={e => setRegPassword(e.target.value)} className={INPUT_CLS} required/>
                    </div>
                    <div>
                      <Label className={LABEL_CLS}>Confirm Password</Label>
                      <Input type="password" placeholder="Re-enter password" value={regConfirm} onChange={e => setRegConfirm(e.target.value)} className={INPUT_CLS} required/>
                    </div>
                    {error && <p className={ERROR_CLS}>{error}</p>}
                    <button type="submit" className="bp" disabled={loading}>{loading ? "Creating Account…" : "Create Account →"}</button>
                  </form>
                  <p className="mt-5.5 text-center text-[12px] text-white/40">
                    Have account? <span className="cursor-pointer font-medium text-white/85" onClick={() => openPanel("signin")}>Sign in</span>
                  </p>
                </>
              )}

              {panel === "register" && registerStep === "success" && (
                <div className="animate-[scaleIn_.4s_ease_both] text-center">
                  <div className="mb-4 text-[52px]">⏳</div>
                  <h2 className="mb-2 text-[22px] font-medium text-white">Request Submitted!</h2>
                  <p className="mb-6 text-[13px] text-white/50">
                    Your access request has been sent to the APEX admin team for approval. You'll be notified once it's reviewed — sign in with the password you just set after that.
                  </p>
                  <div className="liquid-glass mb-5 rounded-[12px] p-3.5">
                    <p className="text-[13px] font-medium text-white">Redirecting to Sign In in <b>{successCount}s</b>…</p>
                  </div>
                  <button className="bp" onClick={() => openPanel("signin")}>Back to Sign In →</button>
                </div>
              )}

              <p className="mt-7 text-center text-[11px] text-white/30">© RP Tech India Ltd.</p>
            </div>
          </div>
        )}
      </div>
    </>
  );
}

export default function HomePage() {
  return (
    <Suspense fallback={<div className="flex min-h-[100dvh] items-center justify-center bg-black" />}>
      <HomePageInner />
    </Suspense>
  );
}
