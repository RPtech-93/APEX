// Apex Universe — three.js scene.
//
// Apex is the big globe in the middle (textured from the dashboard's background video so
// it is the same planet); every feature / agent is a smaller planet on its own randomly
// inclined orbit. Labels are real DOM buttons positioned every frame, so they stay crisp,
// clickable and keyboard-focusable. Meteors streak past in the background and the odd
// asteroid tumbles past the camera.
import * as THREE from "three";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";
import { NOISE_GLSL } from "@/components/space/glsl";
import { createStars, ringTexture } from "@/components/space/sky";
import { APEX_HUE, hueColor } from "@/lib/planetThemes";

const GLOBE_R = 9.5;
const BASE_DIST = 54;
const LIGHT_DIR = new THREE.Vector3(-1, 0.7, 0.3).normalize(); // from the top-left side, like the background video

function seeded(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return () => { h = Math.imul(h ^ (h >>> 15), 2246822507); h = Math.imul(h ^ (h >>> 13), 3266489909); return ((h ^= h >>> 16) >>> 0) / 4294967296; };
}
const easeInOutCubic = t => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const easeOutBack = t => 1 + 2.2 * Math.pow(t - 1, 3) + 1.2 * Math.pow(t - 1, 2);

// Fresnel glow: the bright green rim the background planet has, stronger on the sunlit side.
// `shell` = halo radius / planet radius (back-face halo only): the glow peaks at the planet's
// silhouette and fades to exactly zero at the halo's outer edge.
function atmosphereMaterial({ color = 0x4ade80, power = 3.2, intensity = 1.4, back = true, lightBias = 0.6, shell = 1.16 }) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(color) }, uPower: { value: power }, uIntensity: { value: intensity },
      uLight: { value: LIGHT_DIR.clone() }, uBias: { value: lightBias }, uD0: { value: Math.sqrt(1 - 1 / (shell * shell)) },
    },
    vertexShader: `
      varying vec3 vN; varying vec3 vView; varying vec3 vWorldN;
      void main(){
        vec4 mv = modelViewMatrix * vec4(position,1.0);
        vN = normalize(normalMatrix * normal);
        vWorldN = normalize(mat3(modelMatrix) * normal);
        vView = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: back ? `
      uniform vec3 uColor; uniform float uPower; uniform float uIntensity; uniform vec3 uLight; uniform float uBias; uniform float uD0;
      varying vec3 vN; varying vec3 vView; varying vec3 vWorldN;
      void main(){
        float d = clamp(-dot(vN, vView) / uD0, 0.0, 1.0);
        float rim = pow(d, uPower);
        float lit = mix(1.0 - uBias, 1.0, smoothstep(-0.4, 0.8, dot(vWorldN, uLight)));
        gl_FragColor = vec4(uColor * rim * uIntensity * lit, rim);
      }` : `
      uniform vec3 uColor; uniform float uPower; uniform float uIntensity; uniform vec3 uLight; uniform float uBias;
      varying vec3 vN; varying vec3 vView; varying vec3 vWorldN;
      void main(){
        float f = pow(1.0 - clamp(dot(vN, vView), 0.0, 1.0), uPower);
        float lit = mix(1.0 - uBias, 1.0, smoothstep(-0.3, 0.7, dot(vWorldN, uLight)));
        gl_FragColor = vec4(uColor * f * uIntensity * lit, f);
      }`,
    side: back ? THREE.BackSide : THREE.FrontSide,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}

function glowTexture(inner = "rgba(190,255,210,1)", outer = "rgba(16,185,129,0)") {
  const c = document.createElement("canvas"); c.width = c.height = 128;
  const g = c.getContext("2d");
  const grd = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grd.addColorStop(0, inner); grd.addColorStop(0.25, "rgba(110,231,183,0.55)"); grd.addColorStop(1, outer);
  g.fillStyle = grd; g.fillRect(0, 0, 128, 128);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

function rockGeometry(rand, detail = 1) {
  const geo = new THREE.IcosahedronGeometry(1, detail);
  const p = geo.attributes.position;
  const v = new THREE.Vector3();
  for (let i = 0; i < p.count; i++) {
    v.fromBufferAttribute(p, i);
    v.multiplyScalar(0.7 + rand() * 0.55);
    p.setXYZ(i, v.x * (0.9 + rand() * 0.3), v.y * 0.75, v.z);
  }
  geo.computeVertexNormals();
  return geo;
}

// Recolours a standard material by rotating its surface + glow colours around the grey axis,
// so every planet can share the Apex globe texture yet be its own colour.
function applyHue(mat, deg) {
  if (!deg) return mat;
  const rad = THREE.MathUtils.degToRad(deg);
  mat.onBeforeCompile = sh => {
    sh.uniforms.uHue = { value: rad };
    sh.fragmentShader = "uniform float uHue;\nvec3 hueRot(vec3 c, float a){ const vec3 k = vec3(0.57735); float ca = cos(a); return c * ca + cross(k, c) * sin(a) + k * dot(k, c) * (1.0 - ca); }\n"
      + sh.fragmentShader
        .replace("#include <map_fragment>", "#include <map_fragment>\n  diffuseColor.rgb = max(hueRot(diffuseColor.rgb, uHue), 0.0);")
        .replace("#include <emissivemap_fragment>", "#include <emissivemap_fragment>\n  totalEmissiveRadiance = max(hueRot(totalEmissiveRadiance, uHue), 0.0);");
  };
  mat.customProgramCacheKey = () => "apex-hue";
  return mat;
}

// Big asteroid: a lumpy, cratered rock. Displacement is a function of direction only, so the
// (non-indexed) faces stay joined instead of splitting into shards.
function bigRockGeometry(rand) {
  const geo = new THREE.IcosahedronGeometry(1, 3);
  const p = geo.attributes.position, v = new THREE.Vector3();
  const a = [rand() * 6, rand() * 6, rand() * 6], craters = Array.from({ length: 5 }, () => new THREE.Vector3(rand() - 0.5, rand() - 0.5, rand() - 0.5).normalize());
  for (let i = 0; i < p.count; i++) {
    v.fromBufferAttribute(p, i).normalize();
    let k = 1 + 0.16 * Math.sin(2.3 * v.x + a[0]) * Math.sin(2.9 * v.y + a[1]) + 0.08 * Math.sin(6.1 * v.z + 3.7 * v.x + a[2]) + 0.04 * Math.sin(13 * v.y + 9 * v.z);
    for (const c of craters) { const d = v.distanceTo(c); if (d < 0.38) k -= 0.12 * Math.cos((d / 0.38) * Math.PI * 0.5) ** 2; }
    v.multiplyScalar(k); v.y *= 0.78;
    p.setXYZ(i, v.x, v.y, v.z);
  }
  geo.computeVertexNormals();
  return geo;
}

// A far-off spiral galaxy, painted once on a canvas.
function galaxyTexture(color, seed) {
  const c = document.createElement("canvas"); c.width = c.height = 256;
  const g = c.getContext("2d"), r = seeded(seed);
  const core = g.createRadialGradient(128, 128, 0, 128, 128, 128);
  core.addColorStop(0, "rgba(255,255,255,0.95)"); core.addColorStop(0.08, color); core.addColorStop(0.45, "rgba(0,0,0,0)");
  g.fillStyle = core; g.fillRect(0, 0, 256, 256);
  g.globalCompositeOperation = "lighter";
  for (let arm = 0; arm < 2; arm++) {
    for (let i = 0; i < 900; i++) {
      const t = r() * 4.2, a = t + arm * Math.PI + (r() - 0.5) * 0.5, rad = 6 + t * 26 + (r() - 0.5) * 10;
      const x = 128 + Math.cos(a) * rad, y = 128 + Math.sin(a) * rad * 0.55;
      g.fillStyle = r() < 0.15 ? "rgba(255,255,255,0.5)" : color.replace(/[\d.]+\)$/, `${0.12 + r() * 0.25})`);
      g.fillRect(x, y, 1.4, 1.4);
    }
  }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

// Deep emerald space: never flat black, darkest at the edges of the sky, green clouds and teal
// veils along a galactic band. Painted once into a cube map, so it costs nothing per frame.
function bakeGreenSky(renderer, size = 1024) {
  const scene = new THREE.Scene();
  const dome = new THREE.Mesh(
    new THREE.SphereGeometry(100, 64, 32),
    new THREE.ShaderMaterial({
      side: THREE.BackSide, depthWrite: false,
      vertexShader: `varying vec3 vDir; void main(){ vDir = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`,
      fragmentShader: `
        varying vec3 vDir;
        ${NOISE_GLSL}
        void main(){
          vec3 d = normalize(vDir);
          float band = exp(-pow(dot(d, normalize(vec3(0.3, 0.92, -0.2))) * 2.0, 2.0));
          vec3 col = mix(vec3(0.030, 0.100, 0.080), vec3(0.085, 0.250, 0.195), band);
          vec3 q = d * 2.2;
          vec3 w = vec3(fbm4(q + 1.7), fbm4(q + 9.2), fbm4(q + 4.4));
          float neb = fbm(q * 1.3 + w * 1.6);
          float neb2 = fbm4(q * 2.7 - w);
          float m = smoothstep(0.05, 0.9, neb) * (0.35 + 0.65 * band);
          float region = smoothstep(0.3, 0.75, fbm4(q * 0.7 + 5.0));                     // emerald here, teal-cyan there
          col += mix(vec3(0.08, 0.46, 0.28), vec3(0.04, 0.38, 0.46), region) * m * 0.85; // clouds
          col += vec3(0.05, 0.36, 0.36) * smoothstep(0.25, 0.9, neb2) * 0.6 * (0.3 + band); // teal veils
          col += vec3(0.65, 1.00, 0.80) * pow(max(neb * neb2, 0.0), 3.0) * 0.6;        // bright filaments
          col += vec3(0.42, 0.62, 0.10) * smoothstep(0.55, 0.92, fbm4(q * 1.6 + 11.0)) * band * 0.35; // lime glow
          col += vec3(0.85, 1.00, 0.90) * pow(max(neb, 0.0), 7.0) * 1.1;               // bright star-forming knots
          col *= 1.0 - 0.5 * smoothstep(0.35, 0.8, fbm4(q * 3.4 + w * 2.0)) * band;     // dust lanes
          col = pow(max(col, 0.0), vec3(2.2)) * 1.35; // scene exposure is the production 1.05
          gl_FragColor = vec4(col, 1.0);
          #include <colorspace_fragment>
        }`,
    }),
  );
  scene.add(dome);
  const rt = new THREE.WebGLCubeRenderTarget(size, { generateMipmaps: false, minFilter: THREE.LinearFilter });
  rt.texture.colorSpace = THREE.SRGBColorSpace;
  new THREE.CubeCamera(1, 1000, rt).update(renderer, scene);
  dome.geometry.dispose(); dome.material.dispose();
  return rt;
}

export function createUniverse(container, { onHover, onSelect, sound, reducedMotion = false }) {
  const W = () => container.clientWidth, H = () => container.clientHeight;
  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(W(), H());
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.domElement.style.cssText = "position:absolute;inset:0;width:100%;height:100%;display:block;touch-action:none";
  container.appendChild(renderer.domElement);

  const labelLayer = document.createElement("div");
  labelLayer.style.cssText = "position:absolute;inset:0;pointer-events:none;overflow:hidden;z-index:1"; // own stacking context, above the canvas
  container.appendChild(labelLayer);

  const scene = new THREE.Scene();
  const skyRT = bakeGreenSky(renderer, Math.min(1024, renderer.capabilities.maxCubemapSize));
  scene.background = skyRT.texture;
  const FOV = 32; // narrow lens: less fish-eye, near planets don't balloon
  const camera = new THREE.PerspectiveCamera(FOV, W() / H(), 0.1, 3000);

  const loader = new THREE.TextureLoader();
  const globeTex = loader.load("/apex-globe.jpg"); globeTex.colorSpace = THREE.SRGBColorSpace; globeTex.anisotropy = 8;
  const cloudTex = loader.load("/apex-clouds.png"); cloudTex.colorSpace = THREE.SRGBColorSpace;
  const nebulaTex = loader.load("/apex-nebula.jpg"); nebulaTex.colorSpace = THREE.SRGBColorSpace;
  const glowTex = glowTexture();
  const ownedTextures = [globeTex, cloudTex, nebulaTex, glowTex];

  // ── light: a "sun" top-left, faint green fill so the night side is never pitch black
  const sun = new THREE.DirectionalLight(0xf2fff6, 3.4);
  sun.position.copy(LIGHT_DIR).multiplyScalar(100);
  scene.add(sun);
  scene.add(new THREE.AmbientLight(0x0f3d2a, 0.4));
  scene.add(new THREE.HemisphereLight(0x1f6b4a, 0x000000, 0.25));

  // ── sky: stars, milky way, soft green nebula puffs
  const sky = new THREE.Group(); scene.add(sky);
  {
    const N = 5200, pos = new Float32Array(N * 3), col = new Float32Array(N * 3), r = seeded("stars");
    for (let i = 0; i < N; i++) {
      const u = r() * 2 - 1, th = r() * Math.PI * 2, rad = 500 + r() * 700, s = Math.sqrt(1 - u * u);
      pos.set([rad * s * Math.cos(th), rad * u, rad * s * Math.sin(th)], i * 3);
      const g = r(); const c = g > 0.8 ? [0.75, 1, 0.82] : g > 0.7 ? [1, 0.95, 0.8] : [0.9, 0.95, 1];
      const b = 0.45 + r() * 0.55; col.set(c.map(x => x * b), i * 3);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    geo.setAttribute("color", new THREE.BufferAttribute(col, 3));
    const dot = glowTexture("rgba(255,255,255,1)", "rgba(255,255,255,0)");
    ownedTextures.push(dot);
    sky.add(new THREE.Points(geo, new THREE.PointsMaterial({ size: 3.2, map: dot, vertexColors: true, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true })));
    // milky way band cut from the background video, laid across the sky in two places
    for (const [x, y, z, rot, s] of [[-260, 230, -620, -0.32, 1], [520, -90, 380, 0.5, 0.8]]) {
      const m = new THREE.Mesh(new THREE.PlaneGeometry(1100 * s, 330 * s),
        new THREE.MeshBasicMaterial({ map: nebulaTex, transparent: true, opacity: 0.85, blending: THREE.AdditiveBlending, depthWrite: false }));
      m.position.set(x, y, z); m.lookAt(0, 0, 0); m.rotateZ(rot);
      sky.add(m);
    }
    const puff = glowTexture("rgba(16,185,129,0.55)", "rgba(16,185,129,0)");
    ownedTextures.push(puff);
    const pr = seeded("puffs");
    for (let i = 0; i < 9; i++) {
      const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: puff, transparent: true, opacity: 0.035 + pr() * 0.05, blending: THREE.AdditiveBlending, depthWrite: false }));
      const th = pr() * Math.PI * 2, ph = (pr() - 0.5) * 1.2;
      sp.position.set(Math.cos(th) * 420, Math.sin(ph) * 300, Math.sin(th) * 420);
      sp.scale.setScalar(260 + pr() * 320);
      sky.add(sp);
    }
  }

  // ── Apex: the main globe
  const apex = new THREE.Group(); scene.add(apex);
  apex.rotation.z = 0.36; // axial tilt
  const globe = new THREE.Mesh(
    new THREE.SphereGeometry(GLOBE_R, 128, 96),
    new THREE.MeshStandardMaterial({ map: globeTex, bumpMap: globeTex, bumpScale: 0.6, roughness: 0.82, metalness: 0.05, emissiveMap: globeTex, emissive: 0x4ade80, emissiveIntensity: 0.34 }), // glows green all round, no black night side
  );
  apex.add(globe);
  const clouds = new THREE.Mesh(
    new THREE.SphereGeometry(GLOBE_R * 1.012, 96, 72),
    new THREE.MeshStandardMaterial({ map: cloudTex, transparent: true, opacity: 0.38, depthWrite: false, roughness: 1 }),
  );
  apex.add(clouds);
  const rimFront = new THREE.Mesh(new THREE.SphereGeometry(GLOBE_R * 1.002, 96, 72), atmosphereMaterial({ back: false, power: 3.2, intensity: 1.25, lightBias: 0 }));
  apex.add(rimFront);
  const halo = new THREE.Mesh(new THREE.SphereGeometry(GLOBE_R * 1.18, 96, 72), atmosphereMaterial({ back: true, power: 2.4, intensity: 1.05, lightBias: 0, shell: 1.18 }));
  scene.add(halo);
  // a wide soft corona behind it, so Apex shines like a sun in every direction
  const corona = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: 0x6ee7b7, transparent: true, opacity: 0.12, blending: THREE.AdditiveBlending, depthWrite: false }));
  corona.scale.setScalar(GLOBE_R * 5.2);
  scene.add(corona);

  // ── asteroid belt: sparse tumbling rocks well beyond the planets
  const belt = new THREE.Group(); scene.add(belt);
  belt.rotation.set(0.22, 0, -0.12);
  {
    const br = seeded("belt"), COUNT = reducedMotion ? 100 : 240;
    const rockMat = new THREE.MeshStandardMaterial({ color: 0x9fb5a6, roughness: 1, flatShading: true, emissive: 0x0b2418, emissiveIntensity: 0.6 });
    const inst = new THREE.InstancedMesh(rockGeometry(br, 0), rockMat, COUNT);
    const m = new THREE.Matrix4(), q = new THREE.Quaternion(), e = new THREE.Euler(), s = new THREE.Vector3(), p = new THREE.Vector3();
    for (let i = 0; i < COUNT; i++) {
      const a = br() * Math.PI * 2, rr = 33 + br() * 6 + (br() < 0.2 ? br() * 6 : 0);
      p.set(Math.cos(a) * rr, (br() - 0.5) * 1.6, Math.sin(a) * rr);
      e.set(br() * 6, br() * 6, br() * 6); q.setFromEuler(e);
      s.setScalar(0.05 + Math.pow(br(), 3) * 0.26);
      m.compose(p, q, s); inst.setMatrixAt(i, m);
    }
    belt.add(inst);
  }

  // ── extra twinkling stars, a few far galaxies and two distant worlds
  const twinkle = createStars({ count: 4500, inner: 420, outer: 1000, seed: 3, pixelRatio: Math.min(window.devicePixelRatio || 1, 2) });
  sky.add(twinkle);
  for (const [x, y, z, col, s, seed] of [[-700, 380, -500, "rgba(110,231,183,0.6)", 170, "g1"], [760, 260, 420, "rgba(103,232,249,0.55)", 130, "g2"], [180, -420, -820, "rgba(190,242,100,0.5)", 150, "g3"]]) {
    const tex = galaxyTexture(col, seed); ownedTextures.push(tex);
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false }));
    sp.position.set(x, y, z); sp.scale.set(s, s, 1); sp.material.rotation = seeded(seed)() * Math.PI;
    sky.add(sp);
  }
  const farWorlds = [];
  for (const [x, y, z, r0, hue] of [[-260, 120, -360, 26, 196], [330, -90, 260, 18, 104]]) {
    const w = new THREE.Group(); w.position.set(x, y, z);
    const m = new THREE.Mesh(new THREE.SphereGeometry(r0, 64, 48),
      applyHue(new THREE.MeshStandardMaterial({ map: globeTex, roughness: 0.9, emissiveMap: globeTex, emissive: 0x8affcc, emissiveIntensity: 0.55 }), hue - APEX_HUE));
    w.add(m);
    w.add(new THREE.Mesh(new THREE.SphereGeometry(r0 * 1.2, 48, 32), atmosphereMaterial({ color: new THREE.Color(hueColor(hue, 60)), back: true, power: 2, intensity: 1.3, lightBias: 0, shell: 1.2 })));
    scene.add(w); farWorlds.push(m);
  }
  const bigRocks = new THREE.Group(); scene.add(bigRocks);
  {
    const rr = seeded("bigrocks");
    const mat = new THREE.MeshStandardMaterial({ color: 0x7d8f84, roughness: 0.95, flatShading: true, emissive: 0x0d3324, emissiveIntensity: 0.6 });
    for (let i = 0; i < 7; i++) {
      const rock = new THREE.Mesh(bigRockGeometry(rr), mat);
      const th = (i / 7) * Math.PI * 2 + rr() * 0.5, el = (rr() - 0.5) * 1.1, d = 70 + rr() * 60;
      rock.position.set(Math.cos(th) * Math.cos(el) * d, Math.sin(el) * d * 0.8, Math.sin(th) * Math.cos(el) * d);
      rock.scale.setScalar(2.2 + rr() * 4.5);
      rock.userData.spin = new THREE.Vector3(rr() - 0.5, rr() - 0.5, rr() - 0.5).multiplyScalar(0.25);
      bigRocks.add(rock);
    }
  }
  // satellites circling Apex: gold body, teal solar wings, a blinking beacon
  const satellites = [];
  {
    const sr = seeded("sats");
    const bodyMat = new THREE.MeshStandardMaterial({ color: 0xe8c66a, metalness: 0.85, roughness: 0.3, emissive: 0x3a2a05, emissiveIntensity: 0.5 });
    const panelMat = new THREE.MeshStandardMaterial({ color: 0x1fb5a8, metalness: 0.6, roughness: 0.25, emissive: 0x0b6f66, emissiveIntensity: 0.9, side: THREE.DoubleSide });
    const armMat = new THREE.MeshStandardMaterial({ color: 0xcfd8d3, metalness: 0.9, roughness: 0.3 });
    for (let i = 0; i < 4; i++) {
      const pivot = new THREE.Group();
      pivot.rotation.set((sr() - 0.5) * 1.6, sr() * Math.PI * 2, (sr() - 0.5) * 0.8);
      const sat = new THREE.Group();
      sat.add(new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.42, 0.7), bodyMat));
      const arm = new THREE.Mesh(new THREE.CylinderGeometry(0.03, 0.03, 2.6, 6), armMat); arm.rotation.z = Math.PI / 2; sat.add(arm);
      for (const side of [-1, 1]) {
        const panel = new THREE.Mesh(new THREE.PlaneGeometry(1.0, 0.45), panelMat);
        panel.position.x = side * 0.95; panel.rotation.x = -0.4; sat.add(panel);
      }
      const dish = new THREE.Mesh(new THREE.ConeGeometry(0.2, 0.18, 16, 1, true), armMat); dish.position.z = 0.45; dish.rotation.x = Math.PI / 2; sat.add(dish);
      const beacon = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: i % 2 ? 0xff6b6b : 0x86efac, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }));
      beacon.position.y = 0.32; beacon.scale.setScalar(0.9); sat.add(beacon);
      const radius = GLOBE_R * (1.45 + i * 0.16);
      sat.position.x = radius; sat.scale.setScalar(1.5);
      pivot.add(sat); scene.add(pivot);
      satellites.push({ pivot, sat, beacon, speed: (0.32 - i * 0.04) * (i % 2 ? 1 : -1), phase: sr() * 6.28 });
    }
  }

  // ── feature planets
  const planetGroup = new THREE.Group(); scene.add(planetGroup);
  planetGroup.rotation.set(0.07, 0, 0.04); // the ring sits almost flat, a touch tilted
  let ringR = 18; // set from the planet count in setPlanets
  let orbitLines = null;
  let planets = []; // {def, pivot, body, mesh, hit, label, orbit, scale, appear}
  const hitTargets = [];

  function buildPlanet(def, i, total) {
    const r = seeded(def.id);
    const size = (def.big ? 3.0 : 2.5) * (W() / H() < 1 ? 1.6 : 1); // phones: bigger planets, easier to tap
    // every planet on the same circle, evenly spaced, all moving together
    const orbit = { radius: ringR, incl: 0, node: 0, phase: (i / Math.max(1, total)) * Math.PI * 2, speed: 0.05, spin: 0.15 + r() * 0.3 };
    const pivot = new THREE.Group();
    pivot.rotation.set(orbit.incl, orbit.node, 0);
    const body = new THREE.Group();
    pivot.add(body);
    const hue = def.hue ?? APEX_HUE, tint = new THREE.Color(hueColor(hue, 64));
    const mesh = new THREE.Mesh(
      new THREE.SphereGeometry(size, 64, 48),
      applyHue(new THREE.MeshStandardMaterial({ map: globeTex, bumpMap: globeTex, bumpScale: 0.35, roughness: 0.8, emissiveMap: globeTex, emissive: 0x8affcc, emissiveIntensity: 0.75 }), hue - APEX_HUE),
    );
    // each mini planet shows a different patch of the same surface
    mesh.rotation.set((r() - 0.5) * 0.8, r() * Math.PI * 2, (r() - 0.5) * 0.8);
    body.add(mesh);
    const rim = new THREE.Mesh(new THREE.SphereGeometry(size * 1.002, 48, 32), atmosphereMaterial({ color: tint, back: false, power: 2.6, intensity: 1.8, lightBias: 0 }));
    body.add(rim);
    const glow = new THREE.Mesh(new THREE.SphereGeometry(size * 1.3, 48, 32), atmosphereMaterial({ color: tint, back: true, power: 2.0, intensity: 1.6, lightBias: 0, shell: 1.3 }));
    body.add(glow);
    if (def.agent) {
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(size * 1.4, size * 1.85, 96),
        new THREE.MeshBasicMaterial({ color: tint, transparent: true, opacity: 0.32, side: THREE.DoubleSide, depthWrite: false, blending: THREE.AdditiveBlending }),
      );
      ring.rotation.x = Math.PI / 2 - 0.35; ring.rotation.y = 0.25;
      body.add(ring);
      // a tiny moon for agents
      const moonPivot = new THREE.Group(); body.add(moonPivot);
      const moon = new THREE.Mesh(new THREE.SphereGeometry(size * 0.18, 24, 16), new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: tint, emissiveIntensity: 0.5, roughness: 0.9 }));
      moon.position.set(size * 2.6, 0, 0); moonPivot.add(moon);
      body.userData.moonPivot = moonPivot;
    }
    const hit = new THREE.Mesh(new THREE.SphereGeometry(size * 1.6, 16, 12), new THREE.MeshBasicMaterial({ visible: false }));
    body.add(hit);
    planetGroup.add(pivot);

    const label = document.createElement("button");
    label.type = "button";
    label.className = "uni3d-label";
    label.style.setProperty("--lc", hueColor(hue, 62));
    label.setAttribute("aria-label", `${def.label} — ${def.sub}`);
    label.innerHTML = `<span class="uni3d-ico"></span><span class="uni3d-txt"></span>`;
    label.querySelector(".uni3d-ico").textContent = def.icon || "";
    label.querySelector(".uni3d-txt").textContent = def.label;
    labelLayer.appendChild(label);

    const p = { def, idx: i, pivot, body, mesh, hit, label, orbit, size, scale: 0, hoverK: 0, appear: 0.35 + i * 0.09 };
    hit.userData.planet = p;
    label.addEventListener("mouseenter", () => setHovered(p));
    label.addEventListener("mouseleave", () => setHovered(null));
    label.addEventListener("focus", () => setHovered(p));
    label.addEventListener("blur", () => setHovered(null));
    label.addEventListener("click", e => { e.stopPropagation(); select(p); });
    return p;
  }

  function setPlanets(defs) {
    for (const p of planets) {
      planetGroup.remove(p.pivot);
      p.pivot.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); }); // textures are shared — freed in dispose()
      p.label.remove();
    }
    ringR = Math.max(21, 7 + defs.length * 1.75); // the camera fits the ring, so a bigger ring would shrink everything again
    if (orbitLines) { planetGroup.remove(orbitLines); orbitLines.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); }); }
    orbitLines = new THREE.Group();
    for (const [w, op] of [[0.06, 0.55], [0.9, 0.06]]) {
      const m = new THREE.Mesh(new THREE.RingGeometry(ringR - w, ringR + w, 256),
        new THREE.MeshBasicMaterial({ color: 0x86efac, transparent: true, opacity: op, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false }));
      m.rotation.x = -Math.PI / 2; orbitLines.add(m);
    }
    planetGroup.add(orbitLines);
    belt.scale.setScalar(Math.max(1, (ringR + 13) / 36));
    planets = defs.map((d, i) => buildPlanet(d, i, defs.length));
    buildBeams();
    dustUniforms.uRing.value = ringR;
    hitTargets.length = 0;
    planets.forEach(p => hitTargets.push(p.hit));
  }

  // ── Apex's reach: a beam from the globe to every planet, light pulses running out along it
  const BEAM_SEG = 32;
  const beamMat = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    uniforms: { uTime: { value: 0 }, uFade: { value: 0 } },
    vertexShader: `attribute float aT; attribute float aOff; attribute float aHi; attribute vec3 aCol;
      varying float vT; varying float vOff; varying float vHi; varying vec3 vCol;
      void main(){ vT = aT; vOff = aOff; vHi = aHi; vCol = aCol; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform float uTime; uniform float uFade; varying float vT; varying float vOff; varying float vHi; varying vec3 vCol;
      void main(){
        float head = fract(uTime * (0.32 + vHi * 0.4) + vOff);
        float d = vT - head;
        float pulse = exp(-d * d * 160.0) * smoothstep(0.0, 0.08, vT);
        float base = (0.13 + vHi * 0.35) * smoothstep(0.0, 0.2, vT) * (1.2 - 0.55 * vT);
        gl_FragColor = vec4(vCol * (base + pulse * (1.5 + vHi)) * uFade, 1.0);
      }`,
  });
  let beams = null;
  function buildBeams() {
    if (beams) { planetGroup.remove(beams); beams.geometry.dispose(); beams = null; }
    if (!planets.length) return;
    const n = planets.length * BEAM_SEG * 2;
    const g = new THREE.BufferGeometry();
    const t = new Float32Array(n), off = new Float32Array(n), col = new Float32Array(n * 3);
    planets.forEach((p, i) => {
      const c = new THREE.Color(hueColor(p.def.hue ?? APEX_HUE, 66)), o = seeded(p.def.id + "beam")();
      for (let k = 0; k < BEAM_SEG; k++) for (let e = 0; e < 2; e++) {
        const v = (i * BEAM_SEG + k) * 2 + e;
        t[v] = (k + e) / BEAM_SEG; off[v] = o; col.set([c.r, c.g, c.b], v * 3);
      }
    });
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(n * 3), 3));
    g.setAttribute("aT", new THREE.BufferAttribute(t, 1));
    g.setAttribute("aOff", new THREE.BufferAttribute(off, 1));
    g.setAttribute("aHi", new THREE.BufferAttribute(new Float32Array(n), 1));
    g.setAttribute("aCol", new THREE.BufferAttribute(col, 3));
    beams = new THREE.LineSegments(g, beamMat);
    beams.frustumCulled = false;
    planetGroup.add(beams);
  }
  const beamDir = new THREE.Vector3(), beamA = new THREE.Vector3(), beamB = new THREE.Vector3();
  function updateBeams() {
    if (!beams) return;
    const pos = beams.geometry.attributes.position.array, hi = beams.geometry.attributes.aHi.array;
    planets.forEach((p, i) => {
      beamDir.copy(p.body.position).normalize();
      beamA.copy(beamDir).multiplyScalar(GLOBE_R * 1.08);
      beamB.copy(p.body.position).addScaledVector(beamDir, -p.size * Math.max(p.scale, 0.01) * 1.15);
      const lift = beamA.distanceTo(beamB) * 0.12;
      for (let k = 0; k < BEAM_SEG; k++) for (let e = 0; e < 2; e++) {
        const v = (i * BEAM_SEG + k) * 2 + e, u = (k + e) / BEAM_SEG;
        pos[v * 3] = beamA.x + (beamB.x - beamA.x) * u;
        pos[v * 3 + 1] = beamA.y + (beamB.y - beamA.y) * u + Math.sin(u * Math.PI) * lift;
        pos[v * 3 + 2] = beamA.z + (beamB.z - beamA.z) * u;
        hi[v] = p.hoverK;
      }
    });
    beams.geometry.attributes.position.needsUpdate = true;
    beams.geometry.attributes.aHi.needsUpdate = true;
  }

  // ── a glittering disc of dust around Apex, densest along the planets' ring; inner dust turns faster.
  // Positions are in units of the ring radius (uRing), all motion is in the shader.
  const dustUniforms = { uTime: { value: 0 }, uRing: { value: ringR }, uFade: { value: 0 }, uPR: { value: renderer.getPixelRatio() } };
  const dust = (() => {
    const N = reducedMotion ? 3500 : 9000, dr = seeded("dust");
    const rr = new Float32Array(N), a0 = new Float32Array(N), yy = new Float32Array(N), sz = new Float32Array(N), cc = new Float32Array(N * 3);
    const palette = [[0.53, 0.94, 0.67], [0.37, 0.92, 0.83], [0.75, 0.95, 0.4], [1, 1, 1], [0.2, 0.75, 0.5]];
    for (let i = 0; i < N; i++) {
      const g = dr();
      // 55% hug the ring, the rest spread from just outside the globe to beyond the ring
      const r0 = g < 0.55 ? 1 + (dr() + dr() + dr() - 1.5) * 0.16 : 0.5 + dr() * 0.85;
      rr[i] = r0; a0[i] = dr() * Math.PI * 2;
      yy[i] = (dr() + dr() - 1) * (g < 0.55 ? 0.035 : 0.09);
      sz[i] = 0.6 + Math.pow(dr(), 4) * 3.2;
      const c = palette[Math.floor(dr() * palette.length)], b = 0.35 + dr() * 0.65;
      cc.set([c[0] * b, c[1] * b, c[2] * b], i * 3);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(N * 3), 3)); // unused, placed in the shader
    g.setAttribute("aR", new THREE.BufferAttribute(rr, 1));
    g.setAttribute("aA", new THREE.BufferAttribute(a0, 1));
    g.setAttribute("aY", new THREE.BufferAttribute(yy, 1));
    g.setAttribute("aSize", new THREE.BufferAttribute(sz, 1));
    g.setAttribute("aCol", new THREE.BufferAttribute(cc, 3));
    const m = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, uniforms: dustUniforms,
      vertexShader: `uniform float uTime; uniform float uRing; uniform float uPR; attribute float aR; attribute float aA; attribute float aY; attribute float aSize; attribute vec3 aCol;
        varying vec3 vCol; varying float vTw;
        void main(){
          float ang = aA + uTime * 0.05 * pow(1.0 / aR, 1.5);
          vec3 p = vec3(cos(ang) * aR, aY, sin(ang) * aR) * uRing;
          vec4 mv = modelViewMatrix * vec4(p, 1.0);
          vTw = 0.6 + 0.4 * sin(uTime * (1.5 + aA) + aA * 17.0);
          vCol = aCol;
          gl_PointSize = aSize * uPR * 180.0 / -mv.z;
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `uniform float uFade; varying vec3 vCol; varying float vTw;
        void main(){ vec2 q = gl_PointCoord - 0.5; float d = dot(q, q); if (d > 0.25) discard;
          gl_FragColor = vec4(vCol * exp(-d * 16.0) * vTw * 0.75 * uFade, 1.0); }`,
    });
    const pts = new THREE.Points(g, m); pts.frustumCulled = false;
    planetGroup.add(pts);
    return pts;
  })();

  // ── data packets: little comets racing round the ring, each with a fading tail
  const packets = (() => {
    const P = 9, TAIL = 14, N = P * TAIL;
    const a0 = new Float32Array(N), lag = new Float32Array(N), sp = new Float32Array(N), cc = new Float32Array(N * 3);
    const pr = seeded("packets");
    for (let i = 0; i < P; i++) {
      const start = (i / P) * Math.PI * 2 + pr() * 0.4, speed = (0.22 + pr() * 0.2) * (i % 3 === 2 ? -1 : 1);
      const c = new THREE.Color(hueColor([150, 170, 120, 190][i % 4], 72));
      for (let k = 0; k < TAIL; k++) {
        const v = i * TAIL + k;
        a0[v] = start; lag[v] = k / TAIL; sp[v] = speed; cc.set([c.r, c.g, c.b], v * 3);
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(N * 3), 3));
    g.setAttribute("aA", new THREE.BufferAttribute(a0, 1));
    g.setAttribute("aLag", new THREE.BufferAttribute(lag, 1));
    g.setAttribute("aSp", new THREE.BufferAttribute(sp, 1));
    g.setAttribute("aCol", new THREE.BufferAttribute(cc, 3));
    const m = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, uniforms: dustUniforms,
      vertexShader: `uniform float uTime; uniform float uRing; uniform float uPR; attribute float aA; attribute float aLag; attribute float aSp; attribute vec3 aCol;
        varying vec3 vCol; varying float vK;
        void main(){
          float ang = aA + uTime * aSp - sign(aSp) * aLag * 0.22;
          vec3 p = vec3(cos(ang), 0.0, sin(ang)) * uRing;
          vec4 mv = modelViewMatrix * vec4(p, 1.0);
          vK = 1.0 - aLag; vCol = aCol;
          gl_PointSize = (1.0 + 4.5 * vK * vK) * uPR * 200.0 / -mv.z;
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `uniform float uFade; varying vec3 vCol; varying float vK;
        void main(){ vec2 q = gl_PointCoord - 0.5; float d = dot(q, q); if (d > 0.25) discard;
          gl_FragColor = vec4(mix(vCol, vec3(1.0), vK * vK * 0.6) * exp(-d * 14.0) * vK * 1.4 * uFade, 1.0); }`,
    });
    const pts = new THREE.Points(g, m); pts.frustumCulled = false;
    planetGroup.add(pts);
    return pts;
  })();

  // ── meteors (background streaks) and close fly-by asteroids
  const fx = new THREE.Group(); scene.add(fx);
  const meteors = [], flybys = [];
  const rockMat = new THREE.MeshStandardMaterial({ color: 0x6b7c70, roughness: 0.95, flatShading: true });
  const fr = seeded("fx");
  const tmpV = new THREE.Vector3(), camRight = new THREE.Vector3(), camUp = new THREE.Vector3(), camFwd = new THREE.Vector3();

  function cameraBasis() {
    camera.getWorldDirection(camFwd);
    camRight.crossVectors(camFwd, camera.up).normalize();
    camUp.crossVectors(camRight, camFwd).normalize();
  }

  function spawnMeteor() {
    cameraBasis();
    // far behind the globe, high up, falling diagonally across the view
    const start = new THREE.Vector3().copy(camera.position)
      .addScaledVector(camFwd, 140 + fr() * 160)
      .addScaledVector(camRight, (fr() - 0.5) * 220)
      .addScaledVector(camUp, 60 + fr() * 70);
    const dir = new THREE.Vector3().addScaledVector(camRight, fr() < 0.5 ? -1 : 1).addScaledVector(camUp, -0.9 - fr() * 0.6).addScaledVector(camFwd, -0.25).normalize();
    const len = 18 + fr() * 22;
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(6), 3));
    geo.setAttribute("color", new THREE.BufferAttribute(new Float32Array([0.85, 1, 0.9, 0, 0.15, 0.05]), 3));
    const line = new THREE.Line(geo, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }));
    const head = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true }));
    head.scale.setScalar(4 + fr() * 3);
    fx.add(line); fx.add(head);
    meteors.push({ line, head, pos: start, dir, len, speed: 90 + fr() * 70, life: 0, max: 1.4 + fr() * 0.8 });
  }

  function spawnFlyby() {
    cameraBasis();
    const side = fr() < 0.5 ? -1 : 1;
    const start = new THREE.Vector3().copy(camera.position)
      .addScaledVector(camFwd, 120 + fr() * 60)
      .addScaledVector(camRight, side * (30 + fr() * 30))
      .addScaledVector(camUp, 18 + fr() * 25);
    // aim to pass just beside the camera so it rushes past the viewer
    const target = new THREE.Vector3().copy(camera.position)
      .addScaledVector(camRight, side * (9 + fr() * 6))
      .addScaledVector(camUp, -6 - fr() * 6)
      .addScaledVector(camFwd, -10);
    const rock = new THREE.Mesh(rockGeometry(fr, 1), rockMat);
    rock.scale.setScalar(0.9 + fr() * 1.3);
    rock.position.copy(start);
    const trail = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: 0xffb46b, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, opacity: 0.7 }));
    trail.scale.setScalar(rock.scale.x * 4);
    fx.add(rock); fx.add(trail);
    flybys.push({ rock, trail, start, target, t: 0, dur: 3.2 + fr() * 1.6, spin: new THREE.Vector3(fr(), fr(), fr()).multiplyScalar(2.5), whooshed: false });
  }

  // ── landing warp: hyperspace streaks riding with the camera, and a shockwave on the target
  scene.add(camera); // so camera-space children render
  const STREAKS = reducedMotion ? 160 : 420;
  const streakGeo = new THREE.BufferGeometry();
  const streakPos = new Float32Array(STREAKS * 6), streakCol = new Float32Array(STREAKS * 6);
  const streakSeed = []; // {x, y, z, speed}
  {
    const sr = seeded("streaks");
    for (let i = 0; i < STREAKS; i++) {
      const a = sr() * Math.PI * 2, rr = 1.5 + Math.pow(sr(), 0.6) * 26;
      streakSeed.push({ x: Math.cos(a) * rr, y: Math.sin(a) * rr, z: -20 - sr() * 260, speed: 0.6 + sr() * 0.8 });
      const g = sr(); const c = g > 0.75 ? [1, 1, 1] : g > 0.35 ? [0.55, 1, 0.75] : [0.2, 0.85, 0.55];
      streakCol.set([...c, 0, 0.12, 0.06], i * 6); // bright head, tail fades to dark green
    }
  }
  streakGeo.setAttribute("position", new THREE.BufferAttribute(streakPos, 3));
  streakGeo.setAttribute("color", new THREE.BufferAttribute(streakCol, 3));
  const streakMat = new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false });
  const streaks = new THREE.LineSegments(streakGeo, streakMat);
  streaks.frustumCulled = false; streaks.visible = false;
  camera.add(streaks);
  const shock = new THREE.Mesh(
    new THREE.RingGeometry(0.92, 1, 96),
    new THREE.MeshBasicMaterial({ color: 0xbbf7d0, transparent: true, opacity: 0, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false }),
  );
  shock.visible = false; scene.add(shock);
  const reticle = new THREE.Group(); reticle.visible = false; scene.add(reticle);
  for (const [r0, r1, op, arc] of [[1.0, 1.035, 0.9, Math.PI * 2], [1.16, 1.2, 0.7, Math.PI * 0.55], [1.16, 1.2, 0.7, Math.PI * 0.55]]) {
    const m = new THREE.Mesh(new THREE.RingGeometry(r0, r1, 96, 1, 0, arc),
      new THREE.MeshBasicMaterial({ color: 0x86efac, transparent: true, opacity: 0, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false }));
    m.userData.op = op; reticle.add(m);
  }
  reticle.children[2].rotation.z = Math.PI;

  function updateWarp(k, dt) {
    // lock-on: brackets snap in around the target, spin, then burst outward as we launch
    const ps = flight.planet.size * flight.planet.scale;
    const lk = Math.min(1, flight.t / 0.22), burst = THREE.MathUtils.clamp((flight.t - 0.3) / 0.25, 0, 1);
    reticle.visible = burst < 1;
    reticle.position.copy(worldPos);
    reticle.quaternion.copy(camera.quaternion);
    reticle.scale.setScalar(ps * (2.6 - 1.0 * easeInOutCubic(lk) + burst * 3));
    reticle.children.forEach((m, i) => {
      m.material.opacity = m.userData.op * Math.min(1, lk * 1.5) * (1 - burst);
      if (i) m.rotation.z += dt * 2.4;
    });
    streaks.visible = true;
    // streaks fade in, stretch and rush past as the flight speeds up
    const surge = Math.pow(k, 1.6);
    streakMat.opacity = Math.min(1, k * 2.2) * (k > 0.92 ? (1 - k) / 0.08 : 1);
    for (let i = 0; i < STREAKS; i++) {
      const s0 = streakSeed[i];
      s0.z += dt * (40 + surge * 520) * s0.speed;
      if (s0.z > -2) s0.z -= 280;
      const len = 0.5 + surge * 42 * s0.speed;
      streakPos.set([s0.x, s0.y, s0.z, s0.x, s0.y, s0.z - len], i * 6);
    }
    streakGeo.attributes.position.needsUpdate = true;
    // shockwave pulses out from the planet as we close in
    const sk = THREE.MathUtils.clamp((k - 0.45) / 0.55, 0, 1);
    shock.visible = sk > 0;
    if (sk > 0) {
      shock.position.copy(worldPos);
      shock.quaternion.copy(camera.quaternion);
      shock.scale.setScalar(ps * (1.3 + sk * 5));
      shock.material.opacity = Math.sin(sk * Math.PI) * 0.85;
    }
  }

  // ── composer + bloom for the glow
  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const BLOOM = 0.5;
  const bloom = new UnrealBloomPass(new THREE.Vector2(W(), H()), BLOOM, 0.45, 0.78);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());

  // ── camera rig: orbit around the centre, drag with inertia, wheel/pinch zoom
  const rig = { theta: 0.35, phi: 0.44, dist: BASE_DIST * 3.6, vTheta: 0, vPhi: 0, targetDist: BASE_DIST, mx: 0, my: 0 };
  const lookAt = new THREE.Vector3();
  const flight = { active: false, t: 0, dur: 2.1, from: new THREE.Vector3(), fromLook: new THREE.Vector3(), planet: null, done: false };
  let introT = 0;
  let hovered = null;
  let timeScale = 1;

  // The farthest the camera may sit: exactly far enough that every planet on the ring, with its
  // label, is on screen from the current viewing angle. Found by projecting the ring with a probe
  // camera (perspective makes the near side of the ring drop lower than a flat estimate).
  const probe = new THREE.PerspectiveCamera(FOV, 1, 0.1, 3000);
  const ringPts = [], fitCache = { key: "", dist: BASE_DIST };
  const pv = new THREE.Vector3();
  function fitDistance() {
    const aspect = W() / H();
    const key = `${ringR}|${aspect.toFixed(3)}|${rig.phi.toFixed(2)}|${rig.theta.toFixed(1)}`;
    if (key === fitCache.key) return fitCache.dist;
    planetGroup.updateMatrixWorld(true);
    ringPts.length = 0;
    for (let i = 0; i < 48; i++) {
      const a = (i / 48) * Math.PI * 2;
      for (const dy of [3.4, -3.4]) ringPts.push(new THREE.Vector3(Math.cos(a) * ringR, dy, Math.sin(a) * ringR).applyMatrix4(planetGroup.matrixWorld));
    }
    probe.aspect = aspect; probe.updateProjectionMatrix();
    const fits = d => {
      probe.position.set(Math.sin(rig.theta) * Math.cos(rig.phi) * d, Math.sin(rig.phi) * d, Math.cos(rig.theta) * Math.cos(rig.phi) * d);
      probe.lookAt(0, 0, 0); probe.updateMatrixWorld();
      for (const q of ringPts) {
        pv.copy(q).project(probe);
        // room for the planet's label under it, and the corner buttons
        if (pv.z > 1 || Math.abs(pv.x) > (aspect < 1 ? 0.8 : 0.86) || pv.y < -0.8 || pv.y > 0.78) return false;
      }
      return true;
    };
    let lo = 20, hi = 400;
    for (let i = 0; i < 22; i++) { const mid = (lo + hi) / 2; if (fits(mid)) hi = mid; else lo = mid; }
    fitCache.key = key; fitCache.dist = hi;
    return hi;
  }
  let zoomK = 1; // 1 = whole ring in view (the limit); smaller = zoomed in
  const MIN_ZOOM = 0.42;
  rig.targetDist = fitDistance();
  // phones: look down on the system so the orbits spread over the tall screen
  if (W() / H() < 1) rig.phi = 1.0;

  // ── the frame: big worlds, a galaxy and a nebula glow placed so they sit at the screen's corners
  // in the opening view (they are real objects, so they drift naturally when you drag)
  const corner = new THREE.Group(); scene.add(corner);
  {
    const cam = new THREE.PerspectiveCamera(FOV, W() / H(), 0.1, 3000), d0 = 95;
    cam.position.set(Math.sin(rig.theta) * Math.cos(rig.phi) * d0, Math.sin(rig.phi) * d0, Math.cos(rig.theta) * Math.cos(rig.phi) * d0);
    cam.lookAt(0, 0, 0); cam.updateMatrixWorld();
    const at = (nx, ny, depth) => {
      const v = new THREE.Vector3(nx, ny, 0.5).unproject(cam).sub(cam.position).normalize();
      return cam.position.clone().addScaledVector(v, depth);
    };
    const world = (pos, radius, hue, ring) => {
      const g = new THREE.Group(); g.position.copy(pos);
      const m = new THREE.Mesh(new THREE.SphereGeometry(radius, 96, 64),
        applyHue(new THREE.MeshStandardMaterial({ map: globeTex, bumpMap: globeTex, bumpScale: 0.5, roughness: 0.85, emissiveMap: globeTex, emissive: 0x8affcc, emissiveIntensity: 0.45 }), hue - APEX_HUE));
      g.add(m);
      const c = new THREE.Color(hueColor(hue, 62));
      g.add(new THREE.Mesh(new THREE.SphereGeometry(radius * 1.002, 64, 48), atmosphereMaterial({ color: c, back: false, power: 2.6, intensity: 1.6, lightBias: 0 })));
      g.add(new THREE.Mesh(new THREE.SphereGeometry(radius * 1.18, 64, 48), atmosphereMaterial({ color: c, back: true, power: 2.2, intensity: 1.4, lightBias: 0, shell: 1.18 })));
      if (ring) {
        const rm = new THREE.Mesh(new THREE.RingGeometry(radius * 1.4, radius * 2.0, 128),
          new THREE.MeshBasicMaterial({ map: ringTexture("190,250,225"), color: c, transparent: true, side: THREE.DoubleSide, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0.4 }));
        ownedTextures.push(rm.material.map);
        // RingGeometry's uv.x runs across the disc; the band texture needs it radial
        const uv = rm.geometry.attributes.uv, pp = rm.geometry.attributes.position;
        for (let i = 0; i < uv.count; i++) { const r0 = Math.hypot(pp.getX(i), pp.getY(i)); uv.setXY(i, (r0 - radius * 1.4) / (radius * 0.6), 0.5); }
        rm.rotation.set(-Math.PI / 2 + 0.18, 0.12, 0);
        g.add(rm);
      }
      g.rotation.z = 0.3;
      corner.add(g);
      return m;
    };
    const wide = W() / H() >= 1;
    farWorlds.push(world(at(wide ? -1.1 : -1.2, -1.08, 240), 32, 186, true));   // gas giant rising from bottom-left
    farWorlds.push(world(at(wide ? 1.0 : 1.1, 0.9, 300), 16, 96));               // lime world, top-right
    const gt = galaxyTexture("rgba(103,232,249,0.6)", "corner-galaxy"); ownedTextures.push(gt);
    const gal = new THREE.Sprite(new THREE.SpriteMaterial({ map: gt, transparent: true, opacity: 0.6, blending: THREE.AdditiveBlending, depthWrite: false }));
    gal.position.copy(at(-0.74, 0.74, 900)); gal.scale.set(210, 210, 1); gal.material.rotation = 0.6;
    corner.add(gal);
    for (const [nx, ny, col, sc] of [[0.85, -0.75, 0x2dd4bf, 620], [-0.9, 0.1, 0x4ade80, 480], [0.15, 0.95, 0xa3e635, 420]]) {
      const neb = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: col, transparent: true, opacity: 0.16, blending: THREE.AdditiveBlending, depthWrite: false }));
      neb.position.copy(at(nx, ny, 800)); neb.scale.setScalar(sc);
      corner.add(neb);
    }
  }

  function setHovered(p) {
    if (hovered === p) return;
    if (hovered) hovered.label.classList.remove("is-hover");
    hovered = p;
    if (p) { p.label.classList.add("is-hover"); sound?.hover(p.idx); }
    renderer.domElement.style.cursor = p ? "pointer" : dragging ? "grabbing" : "grab";
    onHover?.(p ? p.def : null);
  }

  function select(p) {
    if (flight.active) return;
    flight.active = true; flight.t = 0; flight.planet = p; flight.done = false;
    flight.from.copy(camera.position); flight.fromLook.copy(lookAt);
    const wc = new THREE.Color(hueColor(p.def.hue ?? APEX_HUE, 72));
    shock.material.color.copy(wc);
    reticle.children.forEach(m => m.material.color.copy(wc));
    sound?.warp(flight.dur);
    setHovered(p);
    labelLayer.classList.add("is-warping");
    onSelect?.(p.def, "start");
  }

  // pointer handling
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  let dragging = false, downX = 0, downY = 0, lastX = 0, lastY = 0, moved = 0;
  const pointers = new Map(); let pinchStart = 0, pinchDist = 0;
  function pick(clientX, clientY) {
    const rect = renderer.domElement.getBoundingClientRect();
    ndc.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    const hit = ray.intersectObjects(hitTargets, false)[0];
    return hit ? hit.object.userData.planet : null;
  }
  function onDown(e) {
    sound?.ensure();
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinchStart = Math.hypot(a.x - b.x, a.y - b.y); pinchDist = zoomK;
    }
    dragging = true; moved = 0; downX = lastX = e.clientX; downY = lastY = e.clientY;
    rig.vTheta = rig.vPhi = 0;
    renderer.domElement.setPointerCapture?.(e.pointerId);
    renderer.domElement.style.cursor = "grabbing";
  }
  function onMove(e) {
    const rect = renderer.domElement.getBoundingClientRect();
    rig.mx = ((e.clientX - rect.left) / rect.width - 0.5) * 2;
    rig.my = ((e.clientY - rect.top) / rect.height - 0.5) * 2;
    if (pointers.has(e.pointerId)) pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y);
      if (pinchStart) zoomK = THREE.MathUtils.clamp(pinchDist * (pinchStart / d), MIN_ZOOM, 1);
      return;
    }
    if (dragging && !flight.active) {
      const dx = e.clientX - lastX, dy = e.clientY - lastY;
      moved += Math.abs(dx) + Math.abs(dy);
      rig.vTheta = -dx * 0.0055; rig.vPhi = dy * 0.004;
      rig.theta += rig.vTheta; rig.phi = THREE.MathUtils.clamp(rig.phi + rig.vPhi, -0.7, 1.15);
      lastX = e.clientX; lastY = e.clientY;
    } else if (!flight.active && e.pointerType === "mouse") {
      setHovered(pick(e.clientX, e.clientY));
    }
  }
  function onUp(e) {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinchStart = 0;
    if (!dragging) return;
    dragging = false;
    renderer.domElement.style.cursor = hovered ? "pointer" : "grab";
    if (moved < 6 && !flight.active) {
      const p = pick(e.clientX, e.clientY);
      if (p) select(p);
    }
  }
  function onWheel(e) {
    e.preventDefault();
    if (flight.active) return;
    zoomK = THREE.MathUtils.clamp(zoomK * (e.deltaY > 0 ? 1.08 : 0.93), MIN_ZOOM, 1);
  }
  const el = renderer.domElement;
  el.addEventListener("pointerdown", onDown);
  el.addEventListener("pointermove", onMove);
  el.addEventListener("pointerup", onUp);
  el.addEventListener("pointercancel", onUp);
  el.addEventListener("pointerleave", () => { if (!dragging) setHovered(null); rig.mx = rig.my = 0; });
  el.addEventListener("wheel", onWheel, { passive: false });
  el.style.cursor = "grab";

  function onResize() {
    const w = W(), h = H();
    if (!w || !h) return;
    camera.aspect = w / h; camera.updateProjectionMatrix();
    renderer.setSize(w, h); composer.setSize(w, h); bloom.setSize(w, h);
    rig.targetDist = fitDistance();
  }
  const ro = new ResizeObserver(onResize); ro.observe(container);

  // ── main loop
  const clock = new THREE.Clock();
  let raf = 0, elapsed = 0, nextMeteor = 1.2, nextFlyby = 5;
  // adaptive quality for slower laptops: drop to 1x pixels, then drop bloom
  let slowFor = 0, quality = 2, useComposer = true;
  const worldPos = new THREE.Vector3(), screen = new THREE.Vector3(), toPlanet = new THREE.Vector3();

  let landedFrames = 0;
  function frame() {
    if (flight.done && ++landedFrames > 2) return;
    raf = requestAnimationFrame(frame);
    const dt = Math.min(0.05, clock.getDelta());
    elapsed += dt;
    introT = Math.min(1, introT + dt / 2.6);

    const wantScale = flight.active ? 0 : hovered ? 0.12 : 1;
    timeScale += (wantScale - timeScale) * Math.min(1, dt * 3);
    const motionK = reducedMotion ? 0.35 : 1;

    // apex spins slowly; clouds drift a touch faster
    globe.rotation.y += dt * 0.035 * motionK;
    clouds.rotation.y += dt * 0.05 * motionK;
    belt.rotation.y += dt * 0.008 * motionK * timeScale;
    sky.rotation.y += dt * 0.002 * motionK;
    twinkle.material.uniforms.uTime.value = elapsed;
    corona.material.opacity = 0.05 + 0.02 * Math.sin(elapsed * 0.8);
    for (const w of farWorlds) w.rotation.y += dt * 0.02 * motionK;
    bigRocks.rotation.y += dt * 0.006 * motionK;
    for (const rock of bigRocks.children) { rock.rotation.x += rock.userData.spin.x * dt * motionK; rock.rotation.y += rock.userData.spin.y * dt * motionK; rock.rotation.z += rock.userData.spin.z * dt * motionK; }
    for (const st of satellites) {
      st.pivot.rotation.y = st.phase + elapsed * st.speed * motionK;
      st.sat.rotation.y = -Math.PI / 2;
      st.beacon.material.opacity = (Math.sin(elapsed * 4 + st.phase) > 0.6 ? 1 : 0.15);
    }

    for (const p of planets) {
      p.orbit.phase += dt * p.orbit.speed * timeScale * motionK;
      const a = p.orbit.phase;
      p.body.position.set(Math.cos(a) * p.orbit.radius, 0, Math.sin(a) * p.orbit.radius);
      p.mesh.rotation.y += dt * p.orbit.spin * motionK;
      if (p.body.userData.moonPivot) p.body.userData.moonPivot.rotation.y += dt * 1.2 * motionK;
      // pop-in during the intro, swell when hovered
      const appear = THREE.MathUtils.clamp((introT * 2.6 - p.appear) / 0.6, 0, 1);
      p.hoverK += ((hovered === p ? 1 : 0) - p.hoverK) * Math.min(1, dt * 8);
      p.scale = (appear < 1 ? easeOutBack(appear) : 1) * (1 + 0.32 * p.hoverK);
      if (flight.active && flight.planet !== p) p.scale *= 1 - 0.55 * easeInOutCubic(flight.t);
      p.body.scale.setScalar(Math.max(0.0001, p.scale));
    }

    // Apex's beams, dust and packets fade in after the planets, and out as we fly to one
    const reach = THREE.MathUtils.clamp(introT * 1.6 - 0.5, 0, 1) * (flight.active ? 1 - easeInOutCubic(flight.t) : 1);
    beamMat.uniforms.uTime.value = elapsed * motionK;
    beamMat.uniforms.uFade.value = reach;
    dustUniforms.uTime.value += dt * motionK * Math.max(timeScale, 0.25);
    dustUniforms.uPR.value = renderer.getPixelRatio(); // adaptive quality may lower it
    dustUniforms.uFade.value = reach;
    updateBeams();

    // camera
    if (!flight.active) {
      if (!dragging) {
        rig.theta += rig.vTheta; rig.phi = THREE.MathUtils.clamp(rig.phi + rig.vPhi, -0.7, 1.15);
        rig.vTheta *= 0.94; rig.vPhi *= 0.9;
        rig.theta += dt * 0.012 * motionK * timeScale; // slow drift so it is never static
      }
      rig.targetDist = fitDistance() * zoomK;
      const introEase = easeInOutCubic(introT);
      const want = THREE.MathUtils.lerp(BASE_DIST * 3.6, rig.targetDist, introEase);
      rig.dist += (want - rig.dist) * Math.min(1, dt * (introT < 1 ? 6 : 4));
      const th = rig.theta + rig.mx * 0.05, ph = rig.phi - rig.my * 0.04;
      camera.position.set(Math.sin(th) * Math.cos(ph) * rig.dist, Math.sin(ph) * rig.dist, Math.cos(th) * Math.cos(ph) * rig.dist);
      lookAt.lerp(new THREE.Vector3(0, 0, 0), Math.min(1, dt * 3));
      camera.lookAt(lookAt);
    } else {
      // fly into the clicked planet
      flight.t = Math.min(1, flight.t + dt / flight.dur);
      // hold for the lock-on, ease back a touch (anticipation), then accelerate hard into the planet
      const tt = THREE.MathUtils.clamp((flight.t - 0.18) / 0.82, 0, 1);
      const k = tt * tt * tt * (tt * (tt * 6 - 15) + 10) - 0.06 * Math.sin(Math.min(1, flight.t / 0.3) * Math.PI);
      flight.planet.body.getWorldPosition(worldPos);
      toPlanet.copy(flight.from).sub(worldPos).normalize();
      const end = worldPos.clone().addScaledVector(toPlanet, flight.planet.size * 1.15 * flight.planet.scale);
      // arc a little upward on the way in so it feels like a flight, not a zoom
      const mid = flight.from.clone().lerp(end, k);
      mid.y += Math.sin(k * Math.PI) * 4;
      camera.position.copy(mid);
      lookAt.copy(flight.fromLook).lerp(worldPos, Math.min(1, k * 1.6));
      camera.lookAt(lookAt);
      camera.rotateZ(Math.sin(k * Math.PI) * 0.22 * (flight.planet.idx % 2 ? 1 : -1)); // banking roll
      camera.fov = FOV + Math.sin(k * Math.PI * 0.5) * 26; // stretch the field of view: warp feel
      camera.updateProjectionMatrix();
      bloom.strength = BLOOM + Math.max(0, k) * 0.7;
      updateWarp(Math.max(0, k), dt);
      if (flight.t >= 1 && !flight.done) { flight.done = true; onSelect?.(flight.planet.def, "arrive"); }
    }

    // atmosphere halo follows the camera direction (it is a back-face shell, nothing to orient) — just keep centred
    halo.position.copy(apex.position);

    // meteors & fly-bys
    if (!reducedMotion && !flight.active && introT >= 1) {
      nextMeteor -= dt; nextFlyby -= dt;
      if (nextMeteor <= 0) { spawnMeteor(); if (fr() < 0.3) spawnMeteor(); nextMeteor = 0.9 + fr() * 2.6; }
      if (nextFlyby <= 0) { spawnFlyby(); nextFlyby = 7 + fr() * 8; }
    }
    for (let i = meteors.length - 1; i >= 0; i--) {
      const m = meteors[i];
      m.life += dt;
      m.pos.addScaledVector(m.dir, m.speed * dt);
      const fade = Math.sin(Math.min(1, m.life / m.max) * Math.PI);
      const arr = m.line.geometry.attributes.position.array;
      arr[0] = m.pos.x; arr[1] = m.pos.y; arr[2] = m.pos.z;
      tmpV.copy(m.pos).addScaledVector(m.dir, -m.len);
      arr[3] = tmpV.x; arr[4] = tmpV.y; arr[5] = tmpV.z;
      m.line.geometry.attributes.position.needsUpdate = true;
      m.line.material.opacity = fade;
      m.head.position.copy(m.pos); m.head.material.opacity = fade;
      if (m.life >= m.max) {
        fx.remove(m.line); fx.remove(m.head);
        m.line.geometry.dispose(); m.line.material.dispose(); m.head.material.dispose();
        meteors.splice(i, 1);
      }
    }
    for (let i = flybys.length - 1; i >= 0; i--) {
      const f = flybys[i];
      f.t += dt / f.dur;
      const k = f.t * f.t * (1.4 - 0.4 * f.t); // accelerates toward the viewer
      f.rock.position.copy(f.start).lerp(f.target, k);
      f.rock.rotation.x += f.spin.x * dt; f.rock.rotation.y += f.spin.y * dt; f.rock.rotation.z += f.spin.z * dt;
      tmpV.copy(f.start).sub(f.target).normalize().multiplyScalar(f.rock.scale.x * 1.4);
      f.trail.position.copy(f.rock.position).add(tmpV);
      f.trail.material.opacity = 0.25 + 0.5 * Math.sin(Math.min(1, f.t) * Math.PI);
      if (!f.whooshed && f.t > 0.62) { f.whooshed = true; sound?.whoosh(0.035); }
      if (f.t >= 1) {
        fx.remove(f.rock); fx.remove(f.trail);
        f.rock.geometry.dispose(); f.trail.material.dispose();
        flybys.splice(i, 1);
      }
    }

    if (introT >= 1 && quality > 0) {
      slowFor = dt > 0.034 ? slowFor + dt : Math.max(0, slowFor - dt * 0.5);
      if (slowFor > 3) {
        slowFor = 0; quality--;
        if (quality === 1) { renderer.setPixelRatio(1); composer.setPixelRatio?.(1); onResize(); }
        else useComposer = false;
      }
    }
    if (useComposer) composer.render(); else renderer.render(scene, camera);

    // labels: project each planet, fade the ones hidden behind Apex
    const w = W(), h = H();
    const camDist = camera.position.length();
    for (const p of planets) {
      p.body.getWorldPosition(worldPos);
      screen.copy(worldPos).project(camera);
      const x = (screen.x * 0.5 + 0.5) * w, y = (-screen.y * 0.5 + 0.5) * h;
      // occluded if the line camera→planet passes through the globe and the planet is farther
      toPlanet.copy(worldPos).sub(camera.position);
      const len = toPlanet.length(); toPlanet.divideScalar(len);
      const tClosest = -camera.position.dot(toPlanet);
      const closest = tmpV.copy(camera.position).addScaledVector(toPlanet, tClosest).length();
      const hidden = tClosest > 0 && tClosest < len && closest < GLOBE_R * 0.98 && len > camDist - GLOBE_R;
      const visible = screen.z < 1 && !hidden && p.scale > 0.3;
      // place label under the planet: approximate its on-screen radius
      const pxR = (p.size * p.scale / (len * Math.tan((camera.fov * Math.PI) / 360))) * (h / 2);
      // keep the whole label on screen (planets at the edge of a phone screen)
      if (!p.labelW) p.labelW = p.label.offsetWidth;
      const half = (p.labelW || 0) / 2, lx = p.labelW ? Math.min(Math.max(x, half + 6), w - half - 6) : x;
      p.label.style.transform = `translate(${lx}px, ${y + pxR + 8}px) translate(-50%, 0)`;
      p.label.style.opacity = visible ? (flight.active && flight.planet !== p ? "0" : "1") : "0";
      p.label.style.pointerEvents = visible && !flight.active ? "auto" : "none";
      p.label.style.zIndex = String(Math.max(1, Math.round(5000 - len * 10))); // nearer planets' labels on top
    }
  }
  frame();

  return {
    setPlanets,
    setReducedMotion(v) { reducedMotion = v; },
    dispose() {
      cancelAnimationFrame(raf);
      ro.disconnect();
      el.removeEventListener("wheel", onWheel);
      setPlanets([]);
      scene.traverse(o => { o.geometry?.dispose?.(); o.material?.dispose?.(); });
      ownedTextures.forEach(t => t.dispose());
      skyRT.dispose();
      composer.dispose?.();
      renderer.dispose();
      renderer.forceContextLoss?.();
      renderer.domElement.remove();
      labelLayer.remove();
    },
  };
}
