"use client";
import { useState, useEffect, useRef } from "react";

export function useVoiceRecorder(onTranscript) {
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const mrRef = useRef(null);
  const chunksRef = useRef([]);
  const cbRef = useRef(onTranscript);
  useEffect(() => { cbRef.current = onTranscript; });

  async function start() {
    if (!navigator.mediaDevices?.getUserMedia) { alert("Microphone requires HTTPS."); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : MediaRecorder.isTypeSupported("audio/ogg") ? "audio/ogg" : "audio/mp4";
      const mr = new MediaRecorder(stream, { mimeType: mime });
      chunksRef.current = [];
      mr.ondataavailable = e => { if (e.data.size > 0) chunksRef.current.push(e.data); };
      mr.onstop = async () => {
        stream.getTracks().forEach(t => t.stop());
        const ext = mime.split("/")[1].split(";")[0];
        const blob = new Blob(chunksRef.current, { type: mime });
        setRecording(false); setTranscribing(true);
        try {
          const form = new FormData();
          form.append("audio", blob, `rec.${ext}`);
          const res = await fetch("/api/assistant/transcribe", { method: "POST", credentials: "include", body: form });
          const d = await res.json().catch(() => ({}));
          const t = (d.transcript || "").trim();
          cbRef.current(t.length >= 3 ? t : "");
        } catch { cbRef.current(""); }
        setTranscribing(false);
      };
      mr.start(); mrRef.current = mr; setRecording(true);
    } catch (err) {
      if (err.name === "NotAllowedError") alert("Microphone permission denied.");
      else console.warn("[Mic]", err);
    }
  }
  function stop() { try { mrRef.current?.stop(); } catch {} }
  function toggle() { if (recording) stop(); else start(); }
  return { recording, transcribing, toggle };
}
