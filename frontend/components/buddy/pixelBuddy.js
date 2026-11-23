// APEX buddy, pixel-art edition: a retro 8-bit satellite bot in the site's emerald palette.
// Drawn cell by cell on a 2D canvas with every cell snapped to whole device pixels, so it is
// razor sharp on any screen. Same API as before: play(name) → seconds, look, setSleeping,
// setHover, dispose.

const COLS = 30, ROWS = 34, CX = 15, CY = 17;

const C = {
  ink: "#03221a",            // outline
  body: "#10b981", hi: "#6ee7b7", hi2: "#d1fae5", shade: "#047857",
  visor: "#021a14", visorHi: "#0f3d33",
  eye: "#5eead4", eyeHi: "#ecfeff", eyeDim: "#2dd4bf",
  arm: "#34d399", hand: "#a7f3d0",
  panel: "#0e7490", panel2: "#155e75", panelHi: "#67e8f9",
  gold: "#fbbf24", gold2: "#fde68a", orange: "#f97316",
  pink: "#f472b6", pinkHi: "#fbcfe8",
  nozzle: "#0f766e", nozzle2: "#115e59",
};

// eye patterns: rows of 0/1 (or a colour key), drawn for the left eye at (x0, y0) and mirrored
const EYES = {
  normal: { w: 2, rows: ["11", "11", "11"] },
  blink: { w: 2, rows: ["00", "00", "11"] },
  happy: { w: 3, rows: ["010", "101", "000"] },
  sleepy: { w: 3, rows: ["000", "000", "111"] },
  wow: { w: 3, rows: ["111", "101", "111"] },
  heart: { w: 3, rows: ["101", "111", "010"], color: "pink" },
};

const ACTIONS = { wave: 2.0, nod: 1.4, spin: 1.2, heart: 2.4, dance: 3.0, scan: 2.8, jump: 1.1, flip: 1.2, think: 2.4, yawn: 2.0 };

export function createBuddy(container) {
  const canvas = document.createElement("canvas");
  canvas.style.cssText = "position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);image-rendering:pixelated;image-rendering:crisp-edges;display:block";
  container.appendChild(canvas);
  const g = canvas.getContext("2d");
  let cell = 5; // device pixels per art cell

  function size() {
    const dpr = window.devicePixelRatio || 1;
    const w = container.clientWidth || 150, h = container.clientHeight || 172;
    const css = Math.min(w / COLS, h / ROWS);
    cell = Math.max(2, Math.round(css * dpr));
    canvas.width = cell * COLS; canvas.height = cell * ROWS;
    canvas.style.width = `${canvas.width / dpr}px`; canvas.style.height = `${canvas.height / dpr}px`;
  }
  size();
  const ro = new ResizeObserver(size); ro.observe(container);

  // ── frame buffer of colour strings (null = empty) ───────────────────────────────────────
  const buf = new Array(COLS * ROWS);
  const clear = () => buf.fill(null);
  const set = (x, y, c) => { if (x >= 0 && y >= 0 && x < COLS && y < ROWS) buf[y * COLS + x] = c; };
  const get = (x, y) => (x >= 0 && y >= 0 && x < COLS && y < ROWS ? buf[y * COLS + x] : null);
  const both = (x, y, c) => { set(x, y, c); set(COLS - 1 - x, y, c); };   // mirrored pair

  // ── the bot ─────────────────────────────────────────────────────────────────────────────
  // round 16×16 body (rows 8–23, cols 7–22) with stepped corners
  const BODY_ROWS = { 8: [10, 19], 9: [8, 21], 22: [8, 21], 23: [10, 19] };
  function bodySpan(y) { return BODY_ROWS[y] || (y > 9 && y < 22 ? [7, 22] : null); }

  function drawBody(p) {
    for (let y = 8; y <= 23; y++) {
      const [a, b] = bodySpan(y);
      for (let x = a; x <= b; x++) {
        let c = C.body;
        if ((x - 7) + (y - 8) < 5) c = C.hi;
        else if ((22 - x) + (23 - y) < 6 || x >= 21) c = C.shade;
        set(x, y, c);
      }
    }
    set(9, 10, C.hi2); set(10, 9, C.hi2); set(8, 11, C.hi2);   // specular glint
    // visor
    for (let y = 11; y <= 16; y++) for (let x = 9; x <= 20; x++) {
      if ((y === 11 || y === 16) && (x === 9 || x === 20)) continue;
      set(x, y, C.visor);
    }
    set(10, 12, C.visorHi); set(11, 12, C.visorHi);
    // chest lights: a little status bar that cycles
    const lights = p.sleeping ? [C.shade, C.shade, C.shade] : [C.gold, C.eye, C.hi2];
    const k = Math.floor(p.time * 3) % 3;
    [[11, 12], [14, 15], [17, 18]].forEach(([a, b], i) => {
      const c = p.sleeping ? C.shade : (i === k ? lights[i] : C.ink);
      set(a, 18, c); set(b, 18, c); set(a, 19, c); set(b, 19, c);
    });
  }

  function drawEyes(p) {
    if (p.eyes === "scan") {
      const x = 10 + Math.round((Math.sin(p.time * 5) * 0.5 + 0.5) * 7);
      for (let y = 12; y <= 14; y++) { set(x, y, C.eyeHi); set(x + 1, y, C.eye); set(x - 1, y, C.eyeDim); }
      return;
    }
    const e = EYES[p.eyes] || EYES.normal;
    const free = p.eyes === "normal" || p.eyes === "blink";
    const lx = free ? p.lx : 0, ly = free ? p.ly : 0, y0 = 12 + ly;
    const pink = e.color === "pink";
    const col = pink ? C.pink : p.sleeping ? C.eyeDim : C.eye;
    const glint = pink ? C.pinkHi : C.eyeHi;
    e.rows.forEach((row, r) => {
      for (let i = 0; i < e.w; i++) {
        if (row[i] !== "1") continue;
        // left eye starts at col 11; the right eye is its mirror (cols 18, 17, 16)
        const xl = 11 + i, xr = COLS - 1 - xl;
        const lit = (pink || p.eyes === "normal") && r === 0;
        set(xl + lx, y0 + r, lit && i === 0 ? glint : col);
        set(xr + lx, y0 + r, lit && i === e.w - 1 ? glint : col);
      }
    });
    if (p.smile) { set(13, 15, C.hi); set(14, 16, C.hi); set(15, 16, C.hi); set(16, 15, C.hi); } // row 16 = visor rim
    if (p.mouthO) { set(14, 15, C.hi); set(15, 15, C.hi); }
  }

  function drawAntenna(p) {
    for (let y = 5; y <= 7; y++) { set(14, y, C.hi); set(15, y, C.shade); }
    const on = !p.sleeping && (Math.floor(p.time * (p.fastBlink ? 8 : 1.6)) % 2 === 0);
    const c = p.sleeping ? C.shade : on ? C.gold2 : C.gold;
    set(14, 3, c); set(15, 3, c); set(14, 4, c); set(15, 4, on ? C.gold : C.orange);
  }

  function drawPanels(p) {
    const shimmer = Math.floor(p.time * 4) % 6;
    for (let y = 8; y <= 11; y++) for (let x = 1; x <= 4; x++) {
      let c = x % 2 ? C.panel : C.panel2;
      if (y === 10) c = C.panelHi;
      if (x === 1 + (shimmer % 4) && y === 8 + (shimmer % 4) && !p.sleeping) c = "#ecfeff";
      both(x, y, c);
    }
    both(5, 10, C.nozzle); both(6, 10, C.nozzle);
  }

  // arm poses for the LEFT arm (screen-left); the right arm uses the mirrored pose
  const ARMS = {
    down: { arm: [[6, 17], [6, 18], [5, 19]], hand: [4, 20] },
    out: { arm: [[6, 17], [5, 17], [4, 17]], hand: [2, 16] },
    up: { arm: [[6, 16], [6, 15], [6, 14]], hand: [5, 12] },
    up2: { arm: [[6, 16], [5, 15], [5, 14]], hand: [4, 12] },
    chin: { arm: [[6, 19], [7, 19], [8, 18]], hand: [9, 16] },
  };
  function drawArm(pose, mirror) {
    const a = ARMS[pose] || ARMS.down;
    const X = x => (mirror ? COLS - 1 - x : x);
    for (const [x, y] of a.arm) set(X(x), y, C.arm);
    const [hx, hy] = a.hand;
    for (let dy = 0; dy < 2; dy++) for (let dx = 0; dx < 2; dx++) set(X(hx + dx), hy + dy, C.hand);
  }

  function drawThruster(p) {
    for (let x = 12; x <= 17; x++) { set(x, 24, x < 15 ? C.nozzle : C.nozzle2); }
    for (let x = 13; x <= 16; x++) set(x, 25, C.nozzle2);
    const f = p.flame;
    if (f <= 0) return;
    const r = p.flick;
    for (let x = 13; x <= 16; x++) set(x, 26, C.gold2);
    if (f > 0.3) for (let x = 13; x <= 16; x++) set(x, 27, (x + r) % 3 ? C.gold : C.gold2);
    if (f > 0.55) { set(14, 28, C.orange); set(15, 28, C.gold); }
    if (f > 0.8) set(14 + (r % 2), 29, C.orange);
    if (f > 1.2) { set(14, 30, C.orange); set(15, 30, C.gold); set(14 + (r % 2), 31, C.orange); }
  }

  // Pac-Man APEX: the same bot rolled into a chomping disc (antenna kept so you know it's APEX)
  function drawPac(p) {
    const R = 10.2, cy = CY + 1;
    const open = 0.08 + Math.abs(Math.sin(p.time * 13)) * 0.7;
    const face = p.dir < 0 ? Math.PI : 0;
    for (let y = 0; y < ROWS; y++) for (let x = 0; x < COLS; x++) {
      const dx = x + 0.5 - CX, dy = y + 0.5 - cy, d = Math.hypot(dx, dy);
      if (d > R) continue;
      let a = Math.atan2(dy, dx) - face; a = Math.atan2(Math.sin(a), Math.cos(a));
      if (Math.abs(a) < open) continue;
      let c = C.body;
      if (dx + dy < -8) c = C.hi; else if (dx + dy > 7) c = C.shade;
      set(x, y, c);
    }
    const ex = Math.round(CX + (p.dir < 0 ? -2 : 1)), ey = cy - 6;
    set(ex, ey, C.visor); set(ex + 1, ey, C.visor); set(ex, ey + 1, C.visor); set(ex + 1, ey + 1, C.visor);
    set(ex, ey, C.eye);
    for (let y = 4; y <= 7; y++) set(14, y, C.hi);
    set(14, 2, C.gold2); set(15, 2, C.gold); set(14, 3, C.gold); set(15, 3, C.orange);
  }

  // 1-cell dark outline around everything drawn so far (classic sprite look)
  const solid = new Uint8Array(COLS * ROWS);
  function outline() {
    for (let i = 0; i < buf.length; i++) solid[i] = buf[i] ? 1 : 0;
    for (let y = 0; y < ROWS; y++) for (let x = 0; x < COLS; x++) {
      if (solid[y * COLS + x]) continue;
      if ((x > 0 && solid[y * COLS + x - 1]) || (x < COLS - 1 && solid[y * COLS + x + 1]) ||
          (y > 0 && solid[(y - 1) * COLS + x]) || (y < ROWS - 1 && solid[(y + 1) * COLS + x])) buf[y * COLS + x] = C.ink;
    }
  }

  // ── particles (drawn untransformed, in cells) ──────────────────────────────────────────
  const parts = [];
  const HEART = ["1010", "1111", "0110"];
  function spawn(kind) {
    if (kind === "heart") parts.push({ kind, x: 20 + Math.random() * 6, y: 12, vy: -6 - Math.random() * 3, life: 1.4 });
    if (kind === "spark") parts.push({ kind, x: 4 + Math.random() * 22, y: 6 + Math.random() * 20, vy: -2, life: 0.5 });
    if (kind === "note") parts.push({ kind, x: Math.random() < 0.5 ? 3 : 24, y: 14, vy: -5, life: 1.2 });
  }
  function drawParts(dt) {
    for (let i = parts.length - 1; i >= 0; i--) {
      const q = parts[i];
      q.life -= dt; q.y += q.vy * dt;
      if (q.life <= 0) { parts.splice(i, 1); continue; }
      const x = Math.round(q.x), y = Math.round(q.y);
      if (q.kind === "heart") HEART.forEach((row, r) => { for (let k = 0; k < 4; k++) if (row[k] === "1") set(x + k, y + r, r === 0 && k === 0 ? C.pinkHi : C.pink); });
      else if (q.kind === "spark") { set(x, y, C.gold2); set(x - 1, y, C.gold); set(x + 1, y, C.gold); set(x, y - 1, C.gold); set(x, y + 1, C.gold); }
      else if (q.kind === "note") { set(x, y, C.hi2); set(x, y + 1, C.hi2); set(x + 1, y - 1, C.hi2); set(x - 1, y + 2, C.hi2); set(x, y + 2, C.hi2); }
    }
  }
  function drawThink(t) {
    const n = Math.floor(t * 3) % 4;
    for (let i = 0; i < 3; i++) if (i < n) { set(22 + i * 2, 4, C.hi2); }
  }

  // ── blit with nearest-neighbour scale (keeps pixels square and sharp) ───────────────────
  const out = new Array(COLS * ROWS);
  function blit(sx, sy, dx, dy) {
    out.fill(null);
    for (let y = 0; y < ROWS; y++) for (let x = 0; x < COLS; x++) {
      const fx = sx === 1 ? x - dx : CX + (x + 0.5 - dx - CX) / sx - 0.5;
      const fy = sy === 1 ? y - dy : CY + (y + 0.5 - dy - CY) / sy - 0.5;
      const ix = Math.round(fx), iy = Math.round(fy);
      if (Math.abs(sx) < 0.08 || Math.abs(sy) < 0.08) continue;
      out[y * COLS + x] = get(ix, iy);
    }
    g.clearRect(0, 0, canvas.width, canvas.height);
    // run-length per row: fewer fillRect calls
    for (let y = 0; y < ROWS; y++) {
      let x = 0;
      while (x < COLS) {
        const c = out[y * COLS + x];
        if (!c) { x++; continue; }
        let e = x + 1; while (e < COLS && out[y * COLS + e] === c) e++;
        g.fillStyle = c; g.fillRect(x * cell, y * cell, (e - x) * cell, cell);
        x = e;
      }
    }
  }

  // ── state + loop ───────────────────────────────────────────────────────────────────────
  const st = { action: null, t: 0, dur: 0, opts: {}, lookT: { x: 0, y: 0 }, sleeping: false, hover: false, blinkAt: 2.5, blinkT: -1, partT: 0 };
  let time = 0, last = performance.now(), flickT = 0, flick = 0, raf = 0;

  // pixel art: 24 fps reads the same (it moves in whole cells) at well under half the work
  const BUDDY_FPS = 24;
  function frame(now) {
    raf = requestAnimationFrame(frame);
    if (now - last < 1000 / BUDDY_FPS - 2) return;
    const dt = Math.min(0.08, (now - last) / 1000); last = now; time += dt;
    if (st.action) { st.t += dt; if (st.t >= st.dur) { st.action = null; } }
    flickT += dt; if (flickT > 0.08) { flickT = 0; flick = (Math.random() * 6) | 0; }

    // blink
    st.blinkAt -= dt;
    if (st.blinkAt <= 0) { st.blinkT = 0.14; st.blinkAt = 2.2 + Math.random() * 3.5; }
    if (st.blinkT > 0) st.blinkT -= dt;

    const p = {
      time, sleeping: st.sleeping && !st.action, eyes: "normal", smile: false, mouthO: false, fastBlink: false,
      lx: Math.max(-1, Math.min(1, Math.round(st.lookT.x * 2))), ly: Math.max(-1, Math.min(1, Math.round(st.lookT.y * 2))),
      armL: "down", armR: "down", flame: 0.7, flick, dir: -1,
    };
    let sx = 1, sy = 1, dx = 0, dy = Math.round(Math.sin(time * 2.2)); // retro 1-cell hover bob
    if (st.hover) { p.eyes = "happy"; p.smile = true; p.armR = "out"; }
    if (st.blinkT > 0 && p.eyes === "normal") p.eyes = "blink";
    if (p.sleeping) { p.eyes = "sleepy"; dy = 1; p.flame = 0.2; }

    const a = st.action, t = st.t, k = st.dur ? t / st.dur : 0;
    st.partT -= dt;
    switch (a) {
      case "wave": p.eyes = "happy"; p.smile = true; p.armR = Math.floor(t * 7) % 2 ? "up" : "up2"; break;
      case "nod": p.eyes = "happy"; p.smile = true; dy += Math.floor(t * 6) % 2; break;
      case "spin": sx = Math.cos(k * Math.PI * 4); p.eyes = "wow"; p.flame = 1.3; break;
      case "heart": p.eyes = "heart"; p.smile = true; if (st.partT <= 0) { spawn("heart"); st.partT = 0.35; } break;
      case "dance": {
        const beat = Math.floor(t * 4) % 2;
        p.eyes = "happy"; p.smile = true; dx = beat ? -1 : 1; dy = -(Math.floor(t * 8) % 2);
        p.armL = beat ? "up" : "out"; p.armR = beat ? "out" : "up";
        if (st.partT <= 0) { spawn("note"); st.partT = 0.45; }
        break;
      }
      case "scan": p.eyes = "scan"; p.fastBlink = true; break;
      case "jump": {
        p.eyes = "wow"; p.armL = p.armR = "up"; p.flame = 1.5;
        dy = -Math.round(Math.sin(Math.PI * k) * 8);
        if (k < 0.12 || k > 0.9) { sy = 0.82; sx = 1.12; dy += 1; }
        if (st.partT <= 0) { spawn("spark"); st.partT = 0.12; }
        break;
      }
      case "flip": sy = Math.cos(k * Math.PI * 2); dy = -Math.round(Math.sin(Math.PI * k) * 5); p.eyes = "wow"; p.flame = 1.4; if (st.partT <= 0) { spawn("spark"); st.partT = 0.1; } break;
      case "think": p.lx = 1; p.ly = -1; p.armR = "chin"; break;
      case "yawn": p.eyes = t < 1.2 ? "sleepy" : "blink"; p.mouthO = t < 1.2; p.armL = p.armR = t < 1 ? "up" : "down"; break;
      case "chomp": p.dir = t < (st.opts.outT || 2.6) ? (st.opts.dir || -1) : -(st.opts.dir || -1); break;
      default: break;
    }

    clear();
    if (a === "chomp") drawPac(p);
    else { drawPanels(p); drawThruster(p); drawBody(p); drawArm(p.armL, false); drawArm(p.armR, true); drawAntenna(p); drawEyes(p); }
    if (a === "think") drawThink(t);
    outline();
    drawParts(dt);
    blit(sx, sy, dx, dy);
  }
  raf = requestAnimationFrame(frame);

  function play(name, opts = {}) {
    if (name === "chomp") { st.action = "chomp"; st.t = 0; st.opts = opts; st.dur = (opts.outT || 2.6) + (opts.backT || 1.6); return st.dur; }
    const dur = ACTIONS[name] || 1.5;
    st.action = name; st.t = 0; st.dur = dur; st.opts = opts;
    return dur;
  }

  return {
    play,
    setExpression() {},
    actions: Object.keys(ACTIONS),
    look(x, y) { st.lookT.x = Math.max(-1, Math.min(1, x)); st.lookT.y = Math.max(-1, Math.min(1, y)); },
    setSleeping(v) { st.sleeping = v; },
    setHover(v) { st.hover = v; },
    dispose() { cancelAnimationFrame(raf); ro.disconnect(); canvas.remove(); },
  };
}
