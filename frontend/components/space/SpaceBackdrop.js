"use client";
import { useEffect, useRef, useState } from "react";

// Full-screen live background for the dashboard pages (see backdropEngine.js). Falls back to
// the original video if the browser has no WebGL.
export default function SpaceBackdrop({ fallbackVideo, className = "" }) {
  const ref = useRef(null);
  const [webgl, setWebgl] = useState(true);

  useEffect(() => {
    let disposed = false, engine = null;
    let ok = false;
    try { const c = document.createElement("canvas"); ok = !!(c.getContext("webgl2") || c.getContext("webgl")); } catch {}
    if (!ok) { setWebgl(false); return; } // eslint-disable-line react-hooks/set-state-in-effect
    import("./backdropEngine").then(({ createBackdrop }) => {
      if (disposed || !ref.current) return;
      try { engine = createBackdrop(ref.current); } catch { setWebgl(false); }
    });
    return () => { disposed = true; engine?.dispose(); };
  }, []);

  if (!webgl && fallbackVideo) {
    return <video src={fallbackVideo} autoPlay muted loop playsInline className={`fixed inset-0 h-full w-full object-cover ${className}`} />;
  }
  return <div ref={ref} aria-hidden="true" className={`fixed inset-0 ${className}`} />;
}
