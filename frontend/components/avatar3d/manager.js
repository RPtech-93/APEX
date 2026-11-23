// One shared WebGL renderer for every 3D avatar on the page.
// Live avatars are drawn into their own 2D canvas each frame (render → drawImage), so even
// several of them use a single GPU context. Static spots (chat bubbles, picker thumbnails)
// get a cached snapshot image instead.
import * as THREE from "three";
import { buildCharacter } from "./character";

const TILE = 384; // render size; drawn down-scaled into each canvas (supersampled = crisp)
let shared = null;

function getShared() {
  if (shared) return shared;
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
  renderer.setPixelRatio(1);
  renderer.setSize(TILE, TILE, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.1;
  renderer.setClearColor(0x000000, 0);
  shared = { renderer, live: new Set(), cache: new Map(), pointer: null, last: performance.now() };
  window.addEventListener("pointermove", e => { shared.pointer = { x: e.clientX, y: e.clientY }; }, { passive: true });
  return shared;
}

// live avatars are small and move gently: 30 fps looks the same and halves the GPU work
const LIVE_FPS = 30;
function loop(now) {
  const s = shared;
  if (now - s.last < 1000 / LIVE_FPS - 2) return;
  const dt = Math.min(0.08, (now - s.last) / 1000); s.last = now;
  for (const inst of s.live) {
    const c = inst.canvas;
    if (!c.isConnected) continue;
    const r = c.getBoundingClientRect();
    if (r.bottom < 0 || r.top > window.innerHeight || r.width === 0) continue; // off-screen: skip
    let look = null;
    if (s.pointer) {
      look = { x: (s.pointer.x - (r.left + r.width / 2)) / 500, y: (s.pointer.y - (r.top + r.height / 2)) / 500 };
    }
    const hover = !!s.pointer && s.pointer.x >= r.left && s.pointer.x <= r.right && s.pointer.y >= r.top && s.pointer.y <= r.bottom;
    inst.rig.update(dt, look, hover);
    s.renderer.render(inst.rig.scene, inst.rig.camera);
    inst.ctx.clearRect(0, 0, c.width, c.height);
    inst.ctx.drawImage(s.renderer.domElement, 0, 0, c.width, c.height);
  }
}

export function attachLive(canvas, cfg) {
  const s = getShared();
  const ctx = canvas.getContext("2d");
  ctx.imageSmoothingQuality = "high";
  const inst = { canvas, ctx, rig: buildCharacter(cfg) };
  s.live.add(inst);
  if (s.live.size === 1) { s.last = performance.now(); s.renderer.setAnimationLoop(loop); }
  return () => {
    s.live.delete(inst);
    inst.rig.dispose();
    if (s.live.size === 0) s.renderer.setAnimationLoop(null);
  };
}

export function snapshot(cfg, px) {
  const s = getShared();
  const key = JSON.stringify(cfg) + "|" + px;
  if (s.cache.has(key)) return s.cache.get(key);
  const rig = buildCharacter(cfg);
  rig.update(0.016, { x: 0, y: 0.05 }, false);
  s.renderer.render(rig.scene, rig.camera);
  // down-scale through a 2D canvas so small snapshots stay smooth
  const c = document.createElement("canvas"); c.width = c.height = px;
  const g = c.getContext("2d"); g.imageSmoothingQuality = "high";
  g.drawImage(s.renderer.domElement, 0, 0, px, px);
  const url = c.toDataURL("image/png");
  rig.dispose();
  if (s.cache.size > 80) s.cache.delete(s.cache.keys().next().value);
  s.cache.set(key, url);
  return url;
}

export function webglAvailable() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); } catch { return false; }
}
