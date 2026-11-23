// Apex Universe sounds — all synthesised with Web Audio (no audio files to ship).
// Browsers only allow audio after a user gesture, so the context is created lazily
// on the first pointer/key press and the ambience fades in from there.

const PENTATONIC = [523.25, 587.33, 659.25, 783.99, 880, 1046.5, 1174.66, 1318.5];

export function createSound() {
  let ctx = null, master = null, ambience = null, enabled = true, unlocked = false;
  // browsers refuse audio before a user gesture: wait for the first one
  const unlock = () => {
    unlocked = true;
    window.removeEventListener("pointerdown", unlock, true);
    window.removeEventListener("keydown", unlock, true);
    ensure();
  };
  window.addEventListener("pointerdown", unlock, true);
  window.addEventListener("keydown", unlock, true);

  function noiseBuffer(seconds, brown = false) {
    const len = Math.floor(ctx.sampleRate * seconds);
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    let last = 0;
    for (let i = 0; i < len; i++) {
      const w = Math.random() * 2 - 1;
      if (brown) { last = (last + 0.02 * w) / 1.02; d[i] = last * 3.5; } else d[i] = w;
    }
    return buf;
  }

  function startAmbience() {
    if (ambience || !ctx) return;
    const out = ctx.createGain();
    out.gain.value = 0;
    out.gain.linearRampToValueAtTime(1, ctx.currentTime + 4);
    const lp = ctx.createBiquadFilter();
    lp.type = "lowpass"; lp.frequency.value = 420; lp.Q.value = 0.7;
    lp.connect(out); out.connect(master);
    const nodes = [];
    // low drone: two detuned fifths, slowly breathing
    for (const [f, g] of [[55, 0.05], [82.4, 0.035], [110.3, 0.018]]) {
      const o = ctx.createOscillator(); o.type = "sine"; o.frequency.value = f;
      const gn = ctx.createGain(); gn.gain.value = g;
      const lfo = ctx.createOscillator(); lfo.frequency.value = 0.05 + Math.random() * 0.07;
      const lfoGain = ctx.createGain(); lfoGain.gain.value = g * 0.6;
      lfo.connect(lfoGain); lfoGain.connect(gn.gain);
      o.connect(gn); gn.connect(lp); o.start(); lfo.start();
      nodes.push(o, lfo);
    }
    // distant solar wind
    const n = ctx.createBufferSource(); n.buffer = noiseBuffer(6, true); n.loop = true;
    const bp = ctx.createBiquadFilter(); bp.type = "bandpass"; bp.frequency.value = 260; bp.Q.value = 0.6;
    const ng = ctx.createGain(); ng.gain.value = 0.05;
    n.connect(bp); bp.connect(ng); ng.connect(out); n.start();
    nodes.push(n);
    ambience = { out, nodes };
  }

  function ensure() {
    if (!enabled || !unlocked) return false;
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return false;
      ctx = new AC();
      master = ctx.createGain(); master.gain.value = 0.9;
      // gentle echo on everything for a sense of space
      const delay = ctx.createDelay(1); delay.delayTime.value = 0.28;
      const fb = ctx.createGain(); fb.gain.value = 0.28;
      const wet = ctx.createGain(); wet.gain.value = 0.35;
      master.connect(ctx.destination);
      master.connect(delay); delay.connect(fb); fb.connect(delay); delay.connect(wet); wet.connect(ctx.destination);
    }
    if (ctx.state === "suspended") ctx.resume();
    startAmbience();
    return true;
  }

  function hover(i = 0) {
    if (!ensure()) return;
    const t = ctx.currentTime;
    const o = ctx.createOscillator(); o.type = "sine";
    o.frequency.setValueAtTime(PENTATONIC[i % PENTATONIC.length], t);
    const o2 = ctx.createOscillator(); o2.type = "triangle";
    o2.frequency.setValueAtTime(PENTATONIC[i % PENTATONIC.length] * 2, t);
    const g = ctx.createGain();
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.045, t + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.5);
    const g2 = ctx.createGain(); g2.gain.value = 0.25;
    o.connect(g); o2.connect(g2); g2.connect(g); g.connect(master);
    o.start(t); o2.start(t); o.stop(t + 0.55); o2.stop(t + 0.55);
  }

  function warp(seconds = 1.5) {
    if (!ensure()) return;
    const t = ctx.currentTime;
    // rising whoosh
    const n = ctx.createBufferSource(); n.buffer = noiseBuffer(seconds + 0.5);
    const bp = ctx.createBiquadFilter(); bp.type = "bandpass"; bp.Q.value = 1.2;
    bp.frequency.setValueAtTime(180, t); bp.frequency.exponentialRampToValueAtTime(3200, t + seconds);
    const g = ctx.createGain();
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.16, t + seconds * 0.8); g.gain.exponentialRampToValueAtTime(0.0001, t + seconds + 0.4);
    n.connect(bp); bp.connect(g); g.connect(master); n.start(t); n.stop(t + seconds + 0.5);
    // engine tone sweeping up
    const o = ctx.createOscillator(); o.type = "sawtooth";
    o.frequency.setValueAtTime(70, t); o.frequency.exponentialRampToValueAtTime(560, t + seconds);
    const lp = ctx.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 900;
    const og = ctx.createGain();
    og.gain.setValueAtTime(0, t); og.gain.linearRampToValueAtTime(0.035, t + seconds * 0.6); og.gain.exponentialRampToValueAtTime(0.0001, t + seconds + 0.2);
    o.connect(lp); lp.connect(og); og.connect(master); o.start(t); o.stop(t + seconds + 0.3);
    // arrival shimmer
    for (const [k, f] of [[0, 1046.5], [1, 1318.5], [2, 1568]]) {
      const s = ctx.createOscillator(); s.type = "sine"; s.frequency.value = f;
      const sg = ctx.createGain(); const st = t + seconds * 0.85 + k * 0.06;
      sg.gain.setValueAtTime(0, st); sg.gain.linearRampToValueAtTime(0.03, st + 0.02); sg.gain.exponentialRampToValueAtTime(0.0001, st + 0.9);
      s.connect(sg); sg.connect(master); s.start(st); s.stop(st + 1);
    }
  }

  function whoosh(gain = 0.03) {
    if (!enabled || !ctx || ctx.state !== "running") return; // only once audio is already live
    const t = ctx.currentTime;
    const n = ctx.createBufferSource(); n.buffer = noiseBuffer(1.2);
    const bp = ctx.createBiquadFilter(); bp.type = "bandpass"; bp.Q.value = 2;
    bp.frequency.setValueAtTime(1800, t); bp.frequency.exponentialRampToValueAtTime(300, t + 1.1);
    const g = ctx.createGain();
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(gain, t + 0.35); g.gain.exponentialRampToValueAtTime(0.0001, t + 1.15);
    n.connect(bp); bp.connect(g); g.connect(master); n.start(t); n.stop(t + 1.2);
  }

  function setEnabled(on) {
    enabled = on;
    if (!ctx) { if (on) ensure(); return; }
    master.gain.cancelScheduledValues(ctx.currentTime);
    master.gain.linearRampToValueAtTime(on ? 0.9 : 0, ctx.currentTime + 0.4);
    if (on) ensure();
  }

  function dispose() {
    window.removeEventListener("pointerdown", unlock, true);
    window.removeEventListener("keydown", unlock, true);
    if (ctx) ctx.close().catch(() => {});
    ctx = null; ambience = null;
  }

  return { ensure, hover, warp, whoosh, setEnabled, dispose, get enabled() { return enabled; } };
}
