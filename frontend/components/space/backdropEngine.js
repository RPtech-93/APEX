// Live page background: the Apex globe rising from the bottom-right over a nebula sky —
// the same composition as the old background video, rendered at the screen's native
// resolution so it is sharp on any display. The motion is very slow, so it redraws at a
// modest rate to leave the GPU free for the page.
import * as THREE from "three";
import { LIGHT_DIR, createApexGlobe } from "./common";
import { bakeNebulaSky, createStars } from "./sky";

export function createBackdrop(container) {
  const W = () => container.clientWidth || window.innerWidth, H = () => container.clientHeight || window.innerHeight;
  const pr = Math.min(window.devicePixelRatio || 1, 2);
  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "low-power" });
  renderer.setPixelRatio(pr);
  renderer.setSize(W(), H());
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.45;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.domElement.style.cssText = "position:absolute;inset:0;width:100%;height:100%;display:block";
  container.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(40, W() / H(), 0.1, 4000);
  const skyRT = bakeNebulaSky(renderer, { brightness: 1.7 });
  scene.background = skyRT.texture;
  scene.backgroundRotation = new THREE.Euler(0.4, 2.2, 0);
  const stars = createStars({ count: 5000, inner: 600, outer: 1500, seed: 7, pixelRatio: pr });
  scene.add(stars);

  const sun = new THREE.DirectionalLight(0xf6fff9, 3.6);
  sun.position.copy(LIGHT_DIR).multiplyScalar(100);
  scene.add(sun);
  scene.add(new THREE.AmbientLight(0x1d5c43, 0.55));

  const apex = createApexGlobe({ radius: 20, renderer, anisotropy: renderer.capabilities.getMaxAnisotropy(), segments: 160 });
  apex.group.rotation.set(-0.9, 0, 0.3); // we see the globe from above: tip the pole away so continents face us, not the ice cap
  scene.add(apex.group); scene.add(apex.halo);
  // the page's planet glows all the way round (its colour comes from the page theme, see layout)
  apex.globe.material.emissiveMap = apex.globe.material.map;
  apex.globe.material.emissive.set(0x8affcc); apex.globe.material.emissiveIntensity = 0.32;
  apex.globe.material.needsUpdate = true;
  apex.halo.material.uniforms.uIntensity.value = 1.5; apex.halo.material.uniforms.uBias.value = 0.15;
  scene.add(new THREE.HemisphereLight(0x9ff5d0, 0x0b4a32, 0.6));

  // place the globe so it rises from the bottom-right corner like the original video
  function layout() {
    const w = W(), h = H(), aspect = w / h;
    camera.aspect = aspect; camera.updateProjectionMatrix();
    renderer.setSize(w, h);
    const dist = 52;
    const halfH = Math.tan((40 * Math.PI) / 360) * dist, halfW = halfH * aspect;
    const pos = new THREE.Vector3(halfW * (aspect > 1 ? 0.62 : 0.55), -halfH * 1.08, -dist);
    apex.group.position.copy(pos); apex.halo.position.copy(pos);
    const scale = Math.max(0.9, Math.min(1.75, halfH / 14.5)); // big: you are standing on it
    apex.group.scale.setScalar(scale); apex.halo.scale.setScalar(scale);
  }
  layout();

  let frameReq = 0;
  const draw = () => { frameReq = 0; renderer.render(scene, camera); };
  const redraw = () => { if (!frameReq) frameReq = requestAnimationFrame(draw); };
  redraw();
  const ro = new ResizeObserver(() => { layout(); redraw(); }); ro.observe(container);

  return {
    dispose() {
      cancelAnimationFrame(frameReq);
      ro.disconnect();
      scene.traverse(o => { o.geometry?.dispose?.(); o.material?.dispose?.(); });
      apex.textures.forEach(t => t.dispose());
      skyRT.dispose();
      renderer.dispose();
      renderer.forceContextLoss?.();
      renderer.domElement.remove();
    },
  };
}
