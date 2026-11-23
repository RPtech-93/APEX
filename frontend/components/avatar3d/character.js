// Builds a stylised 3D character (head-and-shoulders) from an avatar config:
// { gender, hair, hairColor, skin, facialHair, glasses, outfit } — the same choices as the
// avatar picker. Returns { scene, camera, update(dt, look, hover), dispose }.
import * as THREE from "three";

export const HAIR_HEX = {
  black: "#1c1917", darkbrown: "#3f2a1d", brown: "#6b4226", auburn: "#8c3b1f", blonde: "#d6a64f", grey: "#9ca3af",
  white: "#e5e7eb", emerald: "#10b981", blue: "#3b82f6", pink: "#ec4899", purple: "#8b5cf6",
};
export const SKIN_HEX = ["#fde3cf", "#f5cba7", "#e0ac7e", "#c68a5a", "#9a6440", "#6b4329"];

const FRONT = Math.PI / 2; // three.js sphere: phi = PI/2 faces +z (the viewer)
// sphere wedge that leaves the face open: excludes `open` radians centred on the front
const noFront = open => [FRONT + open / 2, Math.PI * 2 - open];

export function buildCharacter(cfg) {
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(20, 1, 0.1, 50); // tight head-and-shoulders framing
  camera.position.set(0, -0.15, 9.2);
  camera.lookAt(0, -0.3, 0);

  // light: warm key, soft fill, emerald rim (the Apex glow)
  scene.add(new THREE.HemisphereLight(0xf4fff9, 0x2a3b33, 0.9));
  const key = new THREE.DirectionalLight(0xfff4e8, 2.2); key.position.set(-3, 4, 6); scene.add(key);
  const fill = new THREE.DirectionalLight(0xdff7ff, 0.7); fill.position.set(4, 0, 4); scene.add(fill);
  const rim = new THREE.DirectionalLight(0x34d399, 2.4); rim.position.set(2.5, 3, -5); scene.add(rim);
  const rim2 = new THREE.DirectionalLight(0x6ee7b7, 1.2); rim2.position.set(-3, -1, -4); scene.add(rim2);

  const owned = [];
  const mat = (o) => { const m = new THREE.MeshStandardMaterial(o); owned.push(m); return m; };
  const geo = (g) => { owned.push(g); return g; };

  const female = cfg.gender === "female";
  const skinCol = new THREE.Color(SKIN_HEX[cfg.skin ?? 2] || SKIN_HEX[2]);
  const hairCol = new THREE.Color(HAIR_HEX[cfg.hairColor] || HAIR_HEX.black);
  const outfitCol = new THREE.Color(cfg.outfit || "#10b981");
  const skin = mat({ color: skinCol, roughness: 0.62, metalness: 0 });
  const skinShade = mat({ color: skinCol.clone().multiplyScalar(0.88), roughness: 0.7 });
  const hair = mat({ color: hairCol, roughness: 0.55, metalness: 0.05 });
  const outfit = mat({ color: outfitCol, roughness: 0.65 });
  const outfitDark = mat({ color: outfitCol.clone().multiplyScalar(0.7), roughness: 0.7 });

  const root = new THREE.Group(); scene.add(root);
  // ── body ────────────────────────────────────────────────────────────────────────────────
  const torso = new THREE.Mesh(geo(new THREE.SphereGeometry(1.25, 48, 32)), outfit);
  torso.scale.set(1.38, 0.95, 0.82); torso.position.set(0, -2.32, 0); root.add(torso);
  const neck = new THREE.Mesh(geo(new THREE.CylinderGeometry(0.32, 0.38, 0.7, 24)), skinShade);
  neck.position.set(0, -1.2, 0); root.add(neck);
  const collar = new THREE.Mesh(geo(new THREE.TorusGeometry(0.43, 0.08, 12, 40)), outfitDark);
  collar.rotation.x = Math.PI / 2; collar.position.set(0, -1.46, 0); root.add(collar);
  const pin = new THREE.Mesh(geo(new THREE.CircleGeometry(0.13, 32)), mat({ color: 0x34d399, emissive: 0x10b981, emissiveIntensity: 0.9, roughness: 0.3 }));
  pin.position.set(0.62, -1.88, 0.93); pin.rotation.set(-0.35, 0.45, 0); root.add(pin);

  const arms = [-1, 1].map(side => {
    const shoulder = new THREE.Group(); shoulder.position.set(side * 1.48, -1.95, 0); root.add(shoulder);
    const upper = new THREE.Mesh(geo(new THREE.CapsuleGeometry(0.27, 0.9, 8, 16)), outfit); upper.position.y = -0.6; shoulder.add(upper);
    const hand = new THREE.Mesh(geo(new THREE.SphereGeometry(0.27, 24, 16)), skin); hand.position.y = -1.25; shoulder.add(hand);
    shoulder.rotation.z = side * 0.12;
    return { shoulder, side, base: side * 0.12 };
  });

  // ── head ────────────────────────────────────────────────────────────────────────────────
  const head = new THREE.Group(); root.add(head);
  const skull = new THREE.Mesh(geo(new THREE.SphereGeometry(1, 64, 48)), skin);
  skull.scale.set(female ? 0.92 : 0.95, 1, 0.96); head.add(skull);
  const jaw = new THREE.Mesh(geo(new THREE.SphereGeometry(0.8, 48, 32)), skin);
  jaw.scale.set(female ? 0.92 : 1, 0.82, 0.95); jaw.position.set(0, -0.36, 0.06); head.add(jaw);
  const showEars = cfg.hair !== "hijab";
  if (showEars) [-1, 1].forEach(s => {
    const ear = new THREE.Mesh(geo(new THREE.SphereGeometry(0.22, 24, 16)), skinShade);
    ear.scale.set(0.5, 1, 0.8); ear.position.set(s * 0.9, -0.05, 0); head.add(ear);
  });

  // eyes (blink = scale the group), pupils follow the cursor
  const eyeWhite = mat({ color: 0xffffff, roughness: 0.2 });
  const irisMat = mat({ color: female ? 0x3b2314 : 0x2a1a10, roughness: 0.25 });
  const shine = new THREE.MeshBasicMaterial({ color: 0xffffff }); owned.push(shine);
  const eyes = [-1, 1].map(s => {
    const g = new THREE.Group(); g.position.set(s * 0.33, 0.06, 0.82); head.add(g);
    const white = new THREE.Mesh(geo(new THREE.SphereGeometry(0.19, 32, 24)), eyeWhite); white.scale.set(1, 1.05, 0.55); g.add(white);
    const iris = new THREE.Group(); g.add(iris);
    const pupil = new THREE.Mesh(geo(new THREE.SphereGeometry(0.115, 24, 16)), irisMat); pupil.position.z = 0.07; pupil.scale.z = 0.5; iris.add(pupil);
    const hl = new THREE.Mesh(geo(new THREE.SphereGeometry(0.035, 12, 8)), shine); hl.position.set(0.04, 0.05, 0.13); iris.add(hl);
    if (female) {
      const lash = new THREE.Mesh(geo(new THREE.TorusGeometry(0.2, 0.025, 6, 20, Math.PI * 0.9)), mat({ color: 0x1a1210 }));
      lash.rotation.z = Math.PI * 0.05; lash.position.set(0, 0.02, 0.04); lash.scale.set(1, 1.05, 1); g.add(lash);
    }
    return { g, iris, s };
  });
  const browMat = mat({ color: hairCol.clone().multiplyScalar(0.8), roughness: 0.7 });
  [-1, 1].forEach(s => {
    const b = new THREE.Mesh(geo(new THREE.CapsuleGeometry(female ? 0.03 : 0.045, 0.24, 6, 12)), browMat);
    b.rotation.z = Math.PI / 2 + s * 0.12; b.position.set(s * 0.34, 0.33, 0.9); head.add(b);
  });
  const nose = new THREE.Mesh(geo(new THREE.SphereGeometry(0.1, 24, 16)), skinShade);
  nose.scale.set(1, 0.95, 1.1); nose.position.set(0, -0.13, 0.98); head.add(nose);
  const mouth = new THREE.Mesh(geo(new THREE.TorusGeometry(0.15, female ? 0.042 : 0.034, 12, 32, Math.PI)), mat({ color: female ? 0xc2416c : 0x8a2b2b, roughness: 0.4 }));
  mouth.rotation.z = Math.PI; mouth.position.set(0, -0.42, 0.9); head.add(mouth);
  if (female) [-1, 1].forEach(s => {
    const blush = new THREE.Mesh(geo(new THREE.CircleGeometry(0.13, 24)), new THREE.MeshBasicMaterial({ color: 0xf472b6, transparent: true, opacity: 0.22, depthWrite: false }));
    owned.push(blush.material);
    blush.position.set(s * 0.55, -0.24, 0.83); blush.lookAt(s * 1.4, -0.3, 2.6); head.add(blush);
  });

  // ── hair ────────────────────────────────────────────────────────────────────────────────
  const H = cfg.hair || "short";
  const cap = (r, tl, tilt = -0.42) => {
    const m = new THREE.Mesh(geo(new THREE.SphereGeometry(r, 48, 32, 0, Math.PI * 2, 0, tl)), hair);
    m.rotation.x = tilt; head.add(m); return m;
  };
  const add = (g, pos, scale, rot) => { const m = new THREE.Mesh(geo(g), hair); if (pos) m.position.set(...pos); if (scale) m.scale.set(...scale); if (rot) m.rotation.set(...rot); head.add(m); return m; };
  let sway = null;
  if (H === "short") cap(1.07, Math.PI * 0.5);
  if (H === "buzz") { const c = cap(1.03, Math.PI * 0.52); c.material = mat({ color: hairCol, roughness: 0.95 }); }
  if (H === "sidepart") { cap(1.08, Math.PI * 0.5); add(new THREE.SphereGeometry(0.55, 32, 24), [-0.32, 0.78, 0.5], [1.45, 0.5, 0.95], [0, 0, 0.32]); }
  if (H === "spiky") {
    cap(1.07, Math.PI * 0.5);
    for (let i = 0; i < 9; i++) {
      const a = -1.2 + (i / 8) * 2.4, tilt = 0.25 + (i % 2) * 0.25;
      const dir = new THREE.Vector3(Math.sin(a) * 0.55, 0.85, Math.cos(a) * 0.35 - tilt).normalize();
      const cone = add(new THREE.ConeGeometry(0.2, 0.62, 16), null);
      cone.position.copy(dir.clone().multiplyScalar(1.02));
      cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
    }
  }
  if (H === "curly") {
    cap(1.05, Math.PI * 0.46);
    let s = 7;
    const rnd = () => ((s = (s * 16807) % 2147483647) / 2147483647);
    for (let i = 0; i < 34; i++) {
      const th = rnd() * Math.PI * 0.5, ph = rnd() * Math.PI * 2;
      const v = new THREE.Vector3(Math.sin(th) * Math.cos(ph), Math.cos(th), Math.sin(th) * Math.sin(ph));
      if (v.z > 0.55 && v.y < 0.75) continue; // keep the forehead clear
      add(new THREE.SphereGeometry(0.2 + rnd() * 0.08, 16, 12), [v.x * 1.06, v.y * 1.06 + 0.05, v.z * 1.06 - 0.05]);
    }
  }
  if (H === "afro") {
    cap(1.08, Math.PI * 0.5);
    const [ps, pl] = noFront(2.0);
    add(new THREE.SphereGeometry(1.5, 48, 32, ps, pl), [0, 0.42, -0.12], [1, 0.92, 0.95]);
    add(new THREE.SphereGeometry(1.45, 48, 32, 0, Math.PI * 2, 0, Math.PI * 0.35), [0, 0.5, -0.1]);
  }
  if (H === "long" || H === "bob" || H === "braid") {
    cap(1.09, Math.PI * 0.52, -0.3);
    const [ps, pl] = noFront(2.1);
    add(new THREE.SphereGeometry(1.13, 48, 32, ps, pl, 0, Math.PI * (H === "bob" ? 0.68 : 0.62)), [0, 0, -0.02]);
    add(new THREE.SphereGeometry(1.1, 32, 16, FRONT - 0.95, 1.9, Math.PI * 0.12, Math.PI * 0.16), [0, 0.02, 0], null); // fringe
    if (H === "long") {
      add(new THREE.CapsuleGeometry(0.9, 1.5, 8, 24), [0, -0.75, -0.45], [1, 1, 0.42]);
      [-1, 1].forEach(s => add(new THREE.CapsuleGeometry(0.26, 1.35, 8, 16), [s * 0.86, -0.78, 0.18], null, [0, 0, s * -0.08]));
    }
    if (H === "braid") {
      for (let i = 0; i < 7; i++) add(new THREE.SphereGeometry(0.19 - i * 0.008, 16, 12), [0.62 + i * 0.03, -0.35 - i * 0.27, 0.42 + Math.sin(i) * 0.03], [1, 1.15, 1]);
    }
  }
  if (H === "ponytail") {
    cap(1.08, Math.PI * 0.52, -0.3);
    add(new THREE.SphereGeometry(1.1, 32, 16, FRONT - 0.95, 1.9, Math.PI * 0.12, Math.PI * 0.14));
    add(new THREE.TorusGeometry(0.13, 0.05, 8, 20), [0, 0.5, -1.02], null, [0.4, 0, 0]);
    sway = new THREE.Group(); sway.position.set(0, 0.5, -1.05); head.add(sway);
    const tail = new THREE.Mesh(geo(new THREE.CapsuleGeometry(0.24, 0.95, 8, 16)), hair);
    tail.position.y = -0.6; tail.rotation.x = 0.2; sway.add(tail);
  }
  if (H === "bun") {
    cap(1.08, Math.PI * 0.52, -0.3);
    add(new THREE.SphereGeometry(1.1, 32, 16, FRONT - 0.95, 1.9, Math.PI * 0.12, Math.PI * 0.14));
    add(new THREE.SphereGeometry(0.44, 32, 24), [0, 1.05, -0.48]);
  }
  if (H === "turban") {
    add(new THREE.SphereGeometry(1.22, 48, 32, 0, Math.PI * 2, 0, Math.PI * 0.5), [0, 0.12, -0.04], [1, 0.9, 1.02]);
    add(new THREE.TorusGeometry(1.03, 0.14, 16, 64), [0, 0.32, 0.02], null, [Math.PI / 2 + 0.22, 0, 0]);
    add(new THREE.TorusGeometry(0.8, 0.1, 12, 48, Math.PI), [0, 0.72, 0.25], null, [0.4, 0, 0.3]);
  }
  if (H === "hijab") {
    const [ps, pl] = noFront(1.75);
    add(new THREE.SphereGeometry(1.2, 48, 32, ps, pl, 0, Math.PI * 0.85), [0, 0.02, -0.02]);
    add(new THREE.SphereGeometry(1.14, 32, 16, FRONT - 0.95, 1.9, 0, Math.PI * 0.27), [0, 0.04, 0]);
    add(new THREE.TorusGeometry(0.98, 0.12, 12, 48, Math.PI * 1.15), [0, -0.12, 0.25], [0.82, 1.05, 1], [0, 0, -Math.PI * 0.075 - 0.02]);
    const drape = new THREE.Mesh(geo(new THREE.CylinderGeometry(0.95, 1.65, 1.5, 48, 1, true)), hair);
    drape.position.set(0, -1.45, -0.08); root.add(drape);
  }

  // ── facial hair ─────────────────────────────────────────────────────────────────────────
  const FH = female ? "none" : cfg.facialHair || "none";
  const fhMat = FH === "stubble" ? new THREE.MeshStandardMaterial({ color: hairCol, transparent: true, opacity: 0.32, roughness: 1, depthWrite: false }) : hair;
  if (fhMat !== hair) owned.push(fhMat);
  if (FH === "stubble" || FH === "full") {
    const beard = new THREE.Mesh(geo(new THREE.SphereGeometry(FH === "full" ? 0.84 : 0.81, 48, 32, FRONT - 1.4, 2.8, Math.PI * 0.5, Math.PI * 0.42)), fhMat);
    beard.scale.copy(jaw.scale); beard.position.copy(jaw.position); head.add(beard);
  }
  if (FH === "mustache" || FH === "goatee" || FH === "full") {
    [-1, 1].forEach(s => {
      const m = new THREE.Mesh(geo(new THREE.CapsuleGeometry(0.05, 0.17, 6, 12)), hair);
      m.rotation.z = Math.PI / 2 + s * 0.35; m.position.set(s * 0.11, -0.3, 0.96); head.add(m);
    });
  }
  if (FH === "goatee") add(new THREE.SphereGeometry(0.15, 24, 16), [0, -0.72, 0.78], [1, 0.85, 0.6]).material = hair;

  // ── glasses ─────────────────────────────────────────────────────────────────────────────
  const G = cfg.glasses || "none";
  if (G !== "none") {
    const frame = mat({ color: G === "shades" ? 0x0b0f0d : 0x111827, roughness: 0.3, metalness: 0.4 });
    eyes.forEach(e => {
      const ring = new THREE.Mesh(geo(G === "round" ? new THREE.TorusGeometry(0.25, 0.03, 12, 40) : new THREE.TorusGeometry(0.27, 0.032, 8, 4)), frame);
      ring.position.set(e.s * 0.34, 0.05, 1.0);
      if (G !== "round") { ring.rotation.z = Math.PI / 4; ring.scale.set(1.12, 0.82, 1); }
      head.add(ring);
      if (G === "shades") {
        const lens = new THREE.Mesh(geo(new THREE.PlaneGeometry(0.4, 0.3)), new THREE.MeshStandardMaterial({ color: 0x0a1210, roughness: 0.1, metalness: 0.6, transparent: true, opacity: 0.88 }));
        owned.push(lens.material);
        lens.position.set(e.s * 0.34, 0.05, 1.005); head.add(lens);
      }
    });
    const bridge = new THREE.Mesh(geo(new THREE.CylinderGeometry(0.022, 0.022, 0.18, 8)), frame);
    bridge.rotation.z = Math.PI / 2; bridge.position.set(0, 0.08, 1.02); head.add(bridge);
  }

  // ── animation ───────────────────────────────────────────────────────────────────────────
  const st = { t: Math.random() * 10, blinkAt: 1 + Math.random() * 3, blink: -1, lookX: 0, lookY: 0, smile: 1, waveT: -1, waveAt: 9 + Math.random() * 10, hovered: false };
  function update(dt, look, hover) {
    st.t += dt;
    torso.scale.y = 0.95 * (1 + Math.sin(st.t * 1.8) * 0.012);
    const lx = look ? Math.max(-1, Math.min(1, look.x)) : Math.sin(st.t * 0.4) * 0.3;
    const ly = look ? Math.max(-1, Math.min(1, look.y)) : 0;
    st.lookX += (lx - st.lookX) * Math.min(1, dt * 5);
    st.lookY += (ly - st.lookY) * Math.min(1, dt * 5);
    head.rotation.y = st.lookX * 0.42;
    head.rotation.x = st.lookY * 0.22 + Math.sin(st.t * 1.1) * 0.015;
    head.rotation.z = Math.sin(st.t * 0.7) * 0.025;
    eyes.forEach(e => { e.iris.position.x = st.lookX * 0.06; e.iris.position.y = -st.lookY * 0.05; });
    // blink
    st.blinkAt -= dt;
    if (st.blinkAt <= 0) { st.blink = 0; st.blinkAt = 2.4 + Math.random() * 3.5; }
    if (st.blink >= 0) {
      st.blink += dt;
      const k = st.blink < 0.07 ? 1 - st.blink / 0.07 : st.blink < 0.16 ? (st.blink - 0.07) / 0.09 : 1;
      eyes.forEach(e => { e.g.scale.y = Math.max(0.06, k); });
      if (st.blink >= 0.16) st.blink = -1;
    }
    // smile + wave on hover (and now and then on its own)
    if (hover && !st.hovered) st.waveT = 0;
    st.hovered = !!hover;
    st.smile += ((hover ? 1.35 : 1) - st.smile) * Math.min(1, dt * 6);
    mouth.scale.set(st.smile, st.smile * 0.9 + 0.1, 1);
    st.waveAt -= dt;
    if (st.waveAt <= 0 && st.waveT < 0) { st.waveT = 0; st.waveAt = 14 + Math.random() * 14; }
    const right = arms[1];
    if (st.waveT >= 0) {
      st.waveT += dt;
      const k = Math.min(1, st.waveT / 0.3) * Math.min(1, Math.max(0, (1.9 - st.waveT) / 0.3));
      right.shoulder.rotation.z = right.base + k * (2.55 + Math.sin(st.waveT * 14) * 0.3);
      if (st.waveT >= 1.9) { st.waveT = -1; right.shoulder.rotation.z = right.base; }
    }
    if (sway) sway.rotation.z = Math.sin(st.t * 2.2) * 0.12 - head.rotation.y * 0.3;
  }

  return {
    scene, camera, update,
    dispose() { owned.forEach(o => o.dispose?.()); },
  };
}
