// Small helpers shared by the Apex space scenes (universe, page backdrop).
import * as THREE from "three";
import { NOISE_GLSL } from "./glsl";

export const LIGHT_DIR = new THREE.Vector3(-1, 0.7, 0.3).normalize(); // sun from the top-left, like the original background video

export function seeded(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return () => { h = Math.imul(h ^ (h >>> 15), 2246822507); h = Math.imul(h ^ (h >>> 13), 3266489909); return ((h ^= h >>> 16) >>> 0) / 4294967296; };
}

export const easeInOutCubic = t => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
export const easeOutBack = t => 1 + 2.2 * Math.pow(t - 1, 3) + 1.2 * Math.pow(t - 1, 2);
export const easeOutCubic = t => 1 - Math.pow(1 - t, 3);

// Fresnel glow. back=true: a halo shell outside the planet that peaks at the silhouette and
// fades to zero at its edge (`shell` = halo radius / planet radius). back=false: inner rim.
// Brighter on the sunlit side.
export function atmosphereMaterial({ color = 0x4ade80, power = 3.2, intensity = 1.4, back = true, lightBias = 0.6, shell = 1.16, lightDir = LIGHT_DIR }) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(color) }, uPower: { value: power }, uIntensity: { value: intensity },
      uLight: { value: lightDir.clone() }, uBias: { value: lightBias }, uD0: { value: Math.sqrt(1 - 1 / (shell * shell)) },
    },
    vertexShader: /* glsl */ `
      varying vec3 vN; varying vec3 vView; varying vec3 vWorldN;
      void main(){
        vec4 mv = modelViewMatrix * vec4(position,1.0);
        vN = normalize(normalMatrix * normal);
        vWorldN = normalize(mat3(modelMatrix) * normal);
        vView = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: back ? /* glsl */ `
      uniform vec3 uColor; uniform float uPower; uniform float uIntensity; uniform vec3 uLight; uniform float uBias; uniform float uD0;
      varying vec3 vN; varying vec3 vView; varying vec3 vWorldN;
      void main(){
        float d = clamp(-dot(vN, vView) / uD0, 0.0, 1.0);
        float rim = pow(d, uPower);
        float lit = mix(1.0 - uBias, 1.0, smoothstep(-0.4, 0.8, dot(vWorldN, uLight)));
        gl_FragColor = vec4(uColor * rim * uIntensity * lit, rim);
      }` : /* glsl */ `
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

export function rockGeometry(rand, detail = 1) {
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

// Paints an equirectangular texture once on the GPU: `body` sets `col` (sRGB) and `alpha`
// from the unit direction `d`. Mapped to match THREE.SphereGeometry's UVs.
function bakeEquirect(renderer, body, w, h) {
  const rt = new THREE.WebGLRenderTarget(w, h, { generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter, magFilter: THREE.LinearFilter });
  rt.texture.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.ShaderMaterial({
    depthTest: false, depthWrite: false,
    vertexShader: /* glsl */ `varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`,
    fragmentShader: /* glsl */ `
      varying vec2 vUv;
      ${NOISE_GLSL}
      void main(){
        float phi = vUv.x * 6.28318530718, theta = (1.0 - vUv.y) * 3.14159265359;
        vec3 d = vec3(-cos(phi) * sin(theta), cos(theta), sin(phi) * sin(theta));
        vec3 col = vec3(0.0); float alpha = 1.0;
        ${body}
        gl_FragColor = vec4(pow(max(col, 0.0), vec3(2.2)), alpha);
        #include <colorspace_fragment>
      }`,
  });
  const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), mat);
  const scene = new THREE.Scene(); scene.add(quad);
  const cam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const prevRT = renderer.getRenderTarget(), prevTM = renderer.toneMapping;
  renderer.toneMapping = THREE.NoToneMapping;
  renderer.setRenderTarget(rt); renderer.render(scene, cam); renderer.setRenderTarget(prevRT);
  renderer.toneMapping = prevTM;
  quad.geometry.dispose(); mat.dispose();
  return rt;
}

// Emerald continents, teal seas, ridged highlands, polar ice, plus a micro-detail layer so
// it stays sharp even when the globe fills half the screen.
const GLOBE_SURFACE = /* glsl */ `
  vec3 p = d * 1.8;
  vec3 w = vec3(fbm4(p * 0.9 + 3.1), fbm4(p * 0.9 + 7.7), fbm4(p * 0.9 + 1.3));
  float h = fbm(p * 1.3 + w * 0.9) + fbm(p * 9.0) * 0.07;
  float lat = abs(d.y);
  if (h < 0.02) {
    col = mix(vec3(0.035, 0.20, 0.20), vec3(0.11, 0.42, 0.37), smoothstep(-0.38, 0.02, h));
    col *= 0.95 + 0.1 * snoise(p * 34.0);
  } else {
    float e = smoothstep(0.02, 0.5, h);
    col = mix(vec3(0.17, 0.42, 0.20), vec3(0.30, 0.50, 0.24), e);
    col = mix(col, vec3(0.55, 0.57, 0.38), smoothstep(0.02, 0.035, h) * (1.0 - smoothstep(0.035, 0.07, h)) * 0.5); // coast
    float r = ridged(p * 4.5 + w);
    col = mix(col, vec3(0.50, 0.55, 0.42), smoothstep(0.55, 0.92, r) * e);
    col *= 0.86 + 0.28 * fbm4(p * 42.0);
  }
  // small, clean polar caps (big ones read as a grey smudge when the globe fills the page)
  col = mix(col, vec3(0.86, 0.95, 0.92), smoothstep(0.935, 0.965, lat + 0.03 * snoise(p * 10.0)));
`;
const GLOBE_CLOUDS = /* glsl */ `
  vec3 p = d * 1.8;
  vec3 w = vec3(fbm4(p * 1.1 + 9.1), fbm4(p * 1.1 + 2.7), 0.0);
  float c = smoothstep(0.16, 0.62, fbm(p * vec3(2.4, 3.4, 2.4) + vec3(w.xy, 0.0) * 1.3 + 11.0));
  c *= 0.65 + 0.35 * fbm4(p * 20.0);
  col = vec3(1.0); alpha = clamp(c, 0.0, 1.0);
`;

// The Apex globe: procedural surface + drifting clouds, lit rim + soft halo.
export function createApexGlobe({ radius, renderer, anisotropy = 8, segments = 128 }) {
  const max = renderer.capabilities.maxTextureSize;
  const tw = max >= 4096 ? 4096 : 2048;
  const surfRT = bakeEquirect(renderer, GLOBE_SURFACE, tw, tw / 2);
  const cloudRT = bakeEquirect(renderer, GLOBE_CLOUDS, tw, tw / 2);
  for (const rt of [surfRT, cloudRT]) { rt.texture.anisotropy = anisotropy; rt.texture.wrapS = THREE.RepeatWrapping; }
  const group = new THREE.Group();
  const globe = new THREE.Mesh(
    new THREE.SphereGeometry(radius, segments, Math.round(segments * 0.75)),
    new THREE.MeshStandardMaterial({ map: surfRT.texture, roughness: 0.78, metalness: 0.04, emissive: 0x0a3a26, emissiveIntensity: 0.22 }),
  );
  const clouds = new THREE.Mesh(
    new THREE.SphereGeometry(radius * 1.012, 96, 72),
    new THREE.MeshStandardMaterial({ map: cloudRT.texture, transparent: true, opacity: 0.72, depthWrite: false, roughness: 1 }),
  );
  const rim = new THREE.Mesh(new THREE.SphereGeometry(radius * 1.002, 96, 72), atmosphereMaterial({ color: 0x6ee7b7, back: false, power: 3.6, intensity: 0.9, lightBias: 0.75 }));
  const halo = new THREE.Mesh(new THREE.SphereGeometry(radius * 1.14, 96, 72), atmosphereMaterial({ color: 0x6ee7b7, back: true, power: 2.4, intensity: 0.75, lightBias: 0.55, shell: 1.14 }));
  group.add(globe, clouds, rim);
  // render targets dispose like textures
  return { group, globe, clouds, halo, textures: [surfRT, cloudRT] };
}
