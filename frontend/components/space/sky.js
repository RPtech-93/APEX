// Space background pieces shared by the Apex Universe and the page backdrop.
// The nebula sky is painted once by a noise shader into a cube map (so it costs nothing per
// frame and is sharp at any resolution); stars twinkle in a tiny point shader.
import * as THREE from "three";
import { NOISE_GLSL } from "./glsl";

// Bright, rich nebula: deep teal base, emerald + cyan clouds, a gold dust lane, faint violet.
// 2048 per face: about one texel per screen pixel, so the clouds are not stretched.
export function bakeNebulaSky(renderer, { size = Math.min(2048, renderer.capabilities.maxCubemapSize), brightness = 1 } = {}) {
  const scene = new THREE.Scene();
  const dome = new THREE.Mesh(
    new THREE.SphereGeometry(100, 64, 32),
    new THREE.ShaderMaterial({
      side: THREE.BackSide, depthWrite: false,
      uniforms: { uBright: { value: brightness } },
      vertexShader: /* glsl */ `varying vec3 vDir; void main(){ vDir = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`,
      fragmentShader: /* glsl */ `
        uniform float uBright; varying vec3 vDir;
        ${NOISE_GLSL}
        void main(){
          vec3 d = normalize(vDir);
          // colours are chosen in display (sRGB) terms, converted to linear at the end
          float band = exp(-pow(dot(d, normalize(vec3(0.35, 0.9, -0.25))) * 2.2, 2.0));
          // lifted base (deep blue-teal, never black), brighter along the galactic band
          vec3 col = mix(vec3(0.050, 0.085, 0.120), vec3(0.085, 0.165, 0.175), band);
          vec3 q = d * 2.2;
          vec3 w = vec3(fbm4(q + 1.7), fbm4(q + 9.2), fbm4(q + 4.4));
          float neb = fbm(q * 1.3 + w * 1.6);
          float neb2 = fbm4(q * 2.7 - w);
          float region = fbm4(q * 0.6 + 31.0);                 // big-scale colour regions
          float blueK = smoothstep(0.35, 0.75, region);
          float violetK = smoothstep(0.55, 0.85, fbm4(q * 0.8 + 57.0));
          float m = smoothstep(0.0, 0.85, neb) * (0.4 + 0.6 * band);
          vec3 cloud = mix(vec3(0.10, 0.50, 0.38), vec3(0.14, 0.36, 0.62), blueK);             // emerald -> sapphire
          col += cloud * m * 0.75;
          col += vec3(0.08, 0.36, 0.44) * smoothstep(0.2, 0.85, neb2) * 0.55 * (0.4 + band);   // cyan veils
          col += vec3(0.42, 0.20, 0.55) * violetK * smoothstep(0.25, 0.9, neb) * 0.55;         // violet nebula
          col += vec3(0.95, 0.55, 0.40) * violetK * smoothstep(0.75, 1.0, neb * 1.15) * 0.35;  // warm pink cores
          col += vec3(0.70, 0.55, 0.22) * smoothstep(0.5, 1.0, neb * neb2 + band * 0.3) * 0.40;  // gold dust
          col += vec3(0.85, 0.95, 1.0) * pow(max(neb * neb2, 0.0), 3.0) * 0.35;                // bright filaments
          col *= 1.0 - 0.45 * smoothstep(0.35, 0.8, fbm4(q * 3.4 + w * 2.0)) * band;            // dust lanes
          col = pow(max(col, 0.0), vec3(2.2));
          gl_FragColor = vec4(col * uBright, 1.0);
          #include <colorspace_fragment>
        }`,
    }),
  );
  scene.add(dome);
  const rt = new THREE.WebGLCubeRenderTarget(size, { generateMipmaps: false, minFilter: THREE.LinearFilter });
  rt.texture.colorSpace = THREE.SRGBColorSpace;
  const cam = new THREE.CubeCamera(1, 1000, rt);
  cam.update(renderer, scene);
  dome.geometry.dispose(); dome.material.dispose();
  return rt;
}

// Stars as round, twinkling points; size in CSS pixels so they stay crisp on retina screens.
export function createStars({ count = 6000, inner = 500, outer = 1200, seed = 1, pixelRatio = 1 } = {}) {
  let s = seed * 9301 + 49297;
  const rand = () => ((s = (s * 9301 + 49297) % 233280) / 233280);
  const pos = new Float32Array(count * 3), col = new Float32Array(count * 3), size = new Float32Array(count), phase = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    const u = rand() * 2 - 1, th = rand() * Math.PI * 2, r = inner + rand() * (outer - inner), k = Math.sqrt(1 - u * u);
    pos.set([r * k * Math.cos(th), r * u, r * k * Math.sin(th)], i * 3);
    const t = rand();
    const c = t > 0.86 ? [0.78, 1, 0.86] : t > 0.74 ? [1, 0.93, 0.78] : t > 0.66 ? [0.8, 0.9, 1] : [1, 1, 1];
    col.set(c, i * 3);
    size[i] = Math.pow(rand(), 6) * 3.2 + 0.9;
    phase[i] = rand() * 6.283;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  geo.setAttribute("color", new THREE.BufferAttribute(col, 3));
  geo.setAttribute("aSize", new THREE.BufferAttribute(size, 1));
  geo.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1));
  const mat = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    uniforms: { uTime: { value: 0 }, uPR: { value: pixelRatio } },
    vertexShader: /* glsl */ `
      attribute float aSize; attribute float aPhase; attribute vec3 color;
      uniform float uTime; uniform float uPR; varying vec3 vCol; varying float vTw;
      void main(){
        vCol = color;
        vTw = 0.55 + 0.45 * sin(uTime * (0.6 + fract(aPhase) * 1.8) + aPhase);
        gl_PointSize = aSize * uPR * (0.85 + 0.3 * vTw);
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: /* glsl */ `
      varying vec3 vCol; varying float vTw;
      void main(){
        vec2 c = gl_PointCoord - 0.5; float d = length(c);
        float a = smoothstep(0.5, 0.0, d); a *= a;
        gl_FragColor = vec4(vCol * vTw * 1.4, a);
      }`,
  });
  return new THREE.Points(geo, mat);
}

function canvasTex(w, h, draw) {
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  draw(c.getContext("2d"), w, h);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

export function radialTexture(stops, size = 256) {
  return canvasTex(size, size, (g, w) => {
    const grd = g.createRadialGradient(w / 2, w / 2, 0, w / 2, w / 2, w / 2);
    stops.forEach(([o, c]) => grd.addColorStop(o, c));
    g.fillStyle = grd; g.fillRect(0, 0, w, w);
  });
}

// A small spiral galaxy drawn once to a canvas (log-spiral arms of soft dots).
export function galaxyTexture({ hue = "155,240,200", core = "255,240,200", arms = 2, seed = 1 } = {}) {
  let s = seed * 7919;
  const rand = () => ((s = (s * 16807) % 2147483647) / 2147483647);
  return canvasTex(512, 512, (g, w) => {
    g.translate(w / 2, w / 2);
    const glow = g.createRadialGradient(0, 0, 0, 0, 0, w * 0.45);
    glow.addColorStop(0, `rgba(${hue},0.35)`); glow.addColorStop(1, `rgba(${hue},0)`);
    g.fillStyle = glow; g.beginPath(); g.arc(0, 0, w * 0.45, 0, Math.PI * 2); g.fill();
    for (let i = 0; i < 5000; i++) {
      const arm = Math.floor(rand() * arms);
      const t = Math.pow(rand(), 0.7) * 4.2;
      const r = 8 + t * 48;
      const a = t * 1.25 + (arm / arms) * Math.PI * 2 + (rand() - 0.5) * (0.5 + t * 0.06);
      const x = Math.cos(a) * r + (rand() - 0.5) * 10, y = Math.sin(a) * r + (rand() - 0.5) * 10;
      const b = Math.max(0, 1 - t / 4.4);
      g.fillStyle = rand() < 0.15 ? `rgba(${core},${0.5 * b})` : `rgba(${hue},${0.45 * b})`;
      g.fillRect(x, y, 1.6, 1.6);
    }
    const c = g.createRadialGradient(0, 0, 0, 0, 0, 40);
    c.addColorStop(0, `rgba(${core},1)`); c.addColorStop(0.4, `rgba(${core},0.5)`); c.addColorStop(1, `rgba(${core},0)`);
    g.fillStyle = c; g.beginPath(); g.arc(0, 0, 40, 0, Math.PI * 2); g.fill();
  });
}

// Banded ring texture for ringed planets (alpha in the texture).
export function ringTexture(rgb = "200,240,220") {
  let s = 4242;
  const rand = () => ((s = (s * 16807) % 2147483647) / 2147483647);
  return canvasTex(512, 8, (g, w, h) => {
    for (let x = 0; x < w; x++) {
      const t = x / w;
      const edge = Math.min(1, t * 6, (1 - t) * 4);
      const a = edge * (0.25 + 0.55 * rand()) * (0.6 + 0.4 * Math.sin(t * 40));
      g.fillStyle = `rgba(${rgb},${Math.max(0, a).toFixed(3)})`;
      g.fillRect(x, 0, 1, h);
    }
  });
}
