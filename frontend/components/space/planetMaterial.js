// Procedural planet surfaces, computed per pixel on the GPU from 3D noise — crisp at any
// size, every planet a different kind of world. Used by the Apex Universe feature planets.
import * as THREE from "three";
import { NOISE_GLSL } from "./glsl";

export const PLANET_TYPES = { terra: 0, gas: 1, ice: 2, molten: 3, ocean: 4, desert: 5, moon: 6, jungle: 7 };

// Palettes (sRGB hex): c1..c5 are surface colours, atmo is the rim/halo colour.
export const PALETTES = {
  terra:   { type: "terra",  c: ["#0b3b52", "#1a7f86", "#2f8f57", "#a8c97a", "#eef7f2"], atmo: "#7ee8c0", city: 1 },
  molten:  { type: "molten", c: ["#221d1a", "#463729", "#ffb547", "#fff1b8", "#000000"], atmo: "#ffc56b" },
  glacier: { type: "ice",    c: ["#e3f7f2", "#a6e6da", "#2e9a93", "#ffffff", "#000000"], atmo: "#a5f3e4" },
  emeraldGas: { type: "gas", c: ["#2f9e6e", "#dcc46c", "#0f5f4a", "#f6e7ab", "#000000"], atmo: "#9ff0c8" },
  ocean:   { type: "ocean",  c: ["#0a3463", "#1b8fc4", "#cdbd8c", "#6aa36b", "#f2f8fb"], atmo: "#7cc8ff" },
  desert:  { type: "desert", c: ["#e8d3a0", "#b98d57", "#f8ebc8", "#8a5f33", "#000000"], atmo: "#ffe2a8" },
  moon:    { type: "moon",   c: ["#c3d0ca", "#6f7f78", "#e9f1ed", "#000000", "#000000"], atmo: "#d7efe6" },
  coolGas: { type: "gas",    c: ["#4f7fa6", "#b4d8e8", "#24466a", "#eaf6ff", "#000000"], atmo: "#b5ddff" },
  jungle:  { type: "jungle", c: ["#0c3b44", "#17656b", "#1d6b3a", "#4f9a3c", "#e0f2e9"], atmo: "#8af0b0" },
  aquaGas: { type: "gas",    c: ["#1f8a9c", "#a9e6e2", "#0d4f63", "#e8fffb", "#000000"], atmo: "#9ef0ff" },
  goldIce: { type: "ice",    c: ["#f4ebcf", "#dcc690", "#9a7b3d", "#fffaf0", "#000000"], atmo: "#ffe9a8" },
  blueTerra: { type: "terra", c: ["#08325a", "#14709b", "#3a8f6a", "#c2d59a", "#ffffff"], atmo: "#8fd3ff", city: 1 },
};

export function createPlanetMaterial(paletteName, { seed = 0, lightDir }) {
  const pal = PALETTES[paletteName] || PALETTES.terra;
  return new THREE.ShaderMaterial({
    uniforms: {
      uType: { value: PLANET_TYPES[pal.type] },
      uC1: { value: new THREE.Color(pal.c[0]) }, uC2: { value: new THREE.Color(pal.c[1]) },
      uC3: { value: new THREE.Color(pal.c[2]) }, uC4: { value: new THREE.Color(pal.c[3]) },
      uC5: { value: new THREE.Color(pal.c[4]) },
      uAtmo: { value: new THREE.Color(pal.atmo) },
      uSeed: { value: seed },
      uCity: { value: pal.city || 0 },
      uTime: { value: 0 },
      uLight: { value: lightDir.clone() },
    },
    vertexShader: /* glsl */ `
      varying vec3 vObj; varying vec3 vN; varying vec3 vView;
      void main(){
        vObj = normalize(position);
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vN = normalize(mat3(modelMatrix) * normal);
        vView = normalize(cameraPosition - wp.xyz);
        gl_Position = projectionMatrix * viewMatrix * wp;
      }`,
    fragmentShader: /* glsl */ `
      uniform int uType; uniform vec3 uC1, uC2, uC3, uC4, uC5, uAtmo, uLight;
      uniform float uSeed, uCity, uTime;
      varying vec3 vObj; varying vec3 vN; varying vec3 vView;
      ${NOISE_GLSL}
      void main(){
        vec3 p = vObj * 1.6 + vec3(uSeed * 7.13, uSeed * 3.71, uSeed * 5.29);
        vec3 col = uC1; float spec = 0.0; float clouds = 0.0; vec3 em = vec3(0.0);
        float lat = abs(vObj.y);

        if (uType == 0 || uType == 4 || uType == 7) {            // terra / ocean / jungle
          float sea = uType == 4 ? 0.22 : (uType == 7 ? -0.28 : 0.02);
          float n = fbm(p * 1.5);
          if (n < sea) {
            col = mix(uC1, uC2, smoothstep(sea - 0.4, sea, n));
            spec = 1.0;
          } else {
            float e = smoothstep(sea, sea + 0.55, n);
            col = mix(uC3, uC4, e);
            col *= 0.85 + 0.3 * ridged(p * 3.2);
            col = mix(col, uC5, clamp(smoothstep(0.52, 0.66, n), 0.0, 1.0));
            if (uCity > 0.5) em = vec3(1.0, 0.78, 0.42) * smoothstep(0.62, 0.8, snoise(p * 26.0)) * (1.0 - e) * 1.4;
          }
          col = mix(col, uC5, smoothstep(0.84, 0.96, lat));
          clouds = smoothstep(0.08, 0.6, fbm4(p * 2.1 + vec3(uTime * 0.015, 0.0, uTime * 0.008)));
          clouds *= uType == 7 ? 0.65 : 0.85;
        } else if (uType == 1) {                                  // gas giant
          float warp = fbm4(vObj * 2.3 + uSeed) * 0.45;
          float b = vObj.y * 5.5 + warp * 2.6 + fbm4(vec3(vObj.x * 0.6, vObj.y * 10.0, vObj.z * 0.6) + uSeed + uTime * 0.01) * 0.5;
          float t = 0.5 + 0.5 * sin(b * 2.3);
          col = mix(uC1, uC2, t);
          col = mix(col, uC3, smoothstep(0.55, 1.0, 0.5 + 0.5 * sin(b * 1.07 + 1.3)) * 0.65);
          vec3 sc = normalize(vec3(0.62, -0.28, 0.73));
          float s = length((vObj - sc) * vec3(1.0, 2.4, 1.0));
          float swirl = fbm4(vObj * 9.0) * 0.04;
          col = mix(uC4, col, smoothstep(0.07 + swirl, 0.2, s));
          spec = 0.15;
        } else if (uType == 2) {                                  // ice / glacier
          float n = fbm4(p * 2.6);
          float r = ridged(p * 2.4);
          col = mix(uC1, uC2, 0.5 + 0.5 * n);
          col = mix(col, uC3, smoothstep(0.62, 0.95, r) * 0.85);
          col = mix(col, uC4, smoothstep(0.7, 0.95, lat));
          spec = 0.55;
        } else if (uType == 3) {                                  // molten gold core
          float n = fbm(p * 1.7);
          float r = ridged(p * 2.1 + vec3(0.0, uTime * 0.01, 0.0));
          col = mix(uC1, uC2, 0.5 + 0.5 * n);
          float vein = smoothstep(0.7, 0.96, r);
          col = mix(col, uC3 * 0.6, vein * 0.5);
          em = mix(uC3, uC4, smoothstep(0.85, 1.0, r)) * vein * 1.5;
          spec = 0.25;
        } else if (uType == 5) {                                  // desert / dunes
          float n = fbm(p * 1.4);
          float dunes = 0.5 + 0.5 * sin(vObj.x * 22.0 + vObj.z * 9.0 + n * 7.0);
          col = mix(uC1, uC2, 0.5 + 0.45 * n);
          col = mix(col, uC3, dunes * 0.28);
          col = mix(col, uC4, smoothstep(0.75, 0.95, ridged(p * 2.8)) * 0.6);
        } else {                                                  // moon / craters
          float n = fbm4(p * 3.5);
          col = mix(uC2, uC1, 0.5 + 0.5 * n);
          for (int i = 0; i < 3; i++) {
            float f = 4.0 + float(i) * 4.5;
            float c = snoise(p * f + float(i) * 11.0);
            float bowl = smoothstep(0.5, 0.75, c);
            float rim = smoothstep(0.42, 0.5, c) - smoothstep(0.5, 0.56, c);
            col *= 1.0 - bowl * 0.22;
            col = mix(col, uC3, rim * 0.35);
          }
        }

        vec3 N = normalize(vN); vec3 L = normalize(uLight); vec3 V = normalize(vView);
        float ndl = dot(N, L);
        float diff = smoothstep(-0.12, 0.9, ndl);
        vec3 lit = col * (0.16 + 1.05 * diff);
        lit = mix(lit, vec3(0.96, 1.0, 0.98) * (0.16 + 1.0 * diff), clouds * 0.9);
        vec3 H = normalize(L + V);
        lit += vec3(1.0, 0.98, 0.92) * pow(max(dot(N, H), 0.0), 70.0) * spec * (1.0 - clouds) * step(0.0, ndl) * 0.7;
        float night = 1.0 - smoothstep(-0.25, 0.12, ndl);
        lit += em * (uType == 3 ? (0.45 + 0.55 * night) : night) * (1.0 - clouds * 0.7);
        float fres = pow(1.0 - max(dot(N, V), 0.0), 3.0);
        lit += uAtmo * fres * (0.18 + 0.75 * smoothstep(-0.3, 0.6, ndl));
        gl_FragColor = vec4(lit, 1.0);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }`,
  });
}

// Inventory Hub: a faceted emerald gem world (glossy, reflects the scene's environment).
export function createCrystalMaterial(envMap) {
  return new THREE.MeshPhysicalMaterial({
    color: 0x0c8f5f, metalness: 0.25, roughness: 0.18, clearcoat: 1, clearcoatRoughness: 0.08,
    envMap, envMapIntensity: 0.55, flatShading: true, emissive: 0x06603f, emissiveIntensity: 0.55,
    sheen: 0.4, sheenColor: new THREE.Color(0xa7f3d0),
  });
}
