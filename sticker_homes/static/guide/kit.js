// Building blocks for the /guide animations: toon materials with an ink outline, bendable
// paper, sticker art, and the machines (printer, roller, cutter...). The scenes themselves
// are in scenes.js; guide.js runs them.
//
// Units: 1 unit = 10 cm, so an A4 sheet is 2.1 x 2.97. Machines face +z, y is up.
import * as T from "../vendor/three-0.188.0.min.js";
export {T};

export const C = {
  ink: 0x23263a, cream: 0xfff6e0, white: 0xffffff, tomato: 0xe8553e, orange: 0xf0703f, teal: 0x2fa39a,
  mint: 0xa9ddd2, sun: 0xf7c948, sky: 0x6fb3e8, grey: 0xc9cedb, steel: 0xe3e6ee, dark: 0x3d4260,
  kraft: 0xdcb887, pink: 0xf49ab0, film: 0xbfe4ff, cyan: 0x12a5dc, magenta: 0xe0348b, yellow: 0xf9cf1c,
};

// ------------------------------------------------------------------ time helpers

export const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
export const lerp = (a, b, t) => a + (b - a) * t;
/** 0 before `a`, 1 after `b`, eased in between: the timeline primitive every scene uses. */
export const seg = (t, a, b) => { const x = clamp((t - a) / (b - a)); return x * x * (3 - 2 * x); };
/** Like seg, but overshoots a little: things that pop into place. */
export const pop = (t, a, b) => { const x = clamp((t - a) / (b - a)) - 1; return 1 + 2.7 * x ** 3 + 1.7 * x * x; };
/** One hop between a and b: 0 -> 1 -> 0. */
export const hop = (t, a, b) => Math.sin(Math.PI * clamp((t - a) / (b - a)));
/** Seeded random numbers, so a scene looks the same on every visit. */
export function rng(seed) {
  return () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
}

// --------------------------------------------------------------------- materials

const ramp = new T.DataTexture(new Uint8Array([150, 215, 255]), 3, 1, T.RedFormat);
ramp.minFilter = ramp.magFilter = T.NearestFilter;
ramp.needsUpdate = true;

export const toon = (color, o = {}) => new T.MeshToonMaterial({color, gradientMap: ramp, ...o});
export const flat = (color, o = {}) => new T.MeshBasicMaterial({color, ...o});
export const glass = (color, opacity, o = {}) => toon(color, {transparent: true, opacity, depthWrite: false, ...o});

const inkMats = new Map();
function inkMat(t) {
  if (!inkMats.has(t)) {
    const m = new T.MeshBasicMaterial({color: C.ink, side: T.BackSide});
    m.onBeforeCompile = s => {
      s.uniforms.uInk = {value: t};
      s.vertexShader = "uniform float uInk;\n" + s.vertexShader.replace("#include <begin_vertex>",
        "vec3 transformed = position + normalize(normal) * uInk;");
    };
    inkMats.set(t, m);
  }
  return inkMats.get(t);
}

/** Paper: a printed face (`map`), a plain back, and switches for what can happen to it. */
export function sheetMat(map, {map2 = map, back = 0xf6f1e6, ...o} = {}) {
  const u = {
    uReveal: {value: 1}, // how much is printed, from the bottom edge up
    uMix: {value: 0}, uMap2: {value: map2}, // crossfade to a second picture
    uGloss: {value: 0}, uHolo: {value: 0}, uTime: {value: 0},
    uBack: {value: new T.Color(back)},
  };
  const m = toon(C.white, {map, side: T.DoubleSide, ...o});
  m.onBeforeCompile = s => {
    Object.assign(s.uniforms, u);
    s.fragmentShader = `uniform float uReveal, uMix, uGloss, uHolo, uTime; uniform sampler2D uMap2; uniform vec3 uBack;
      ` + s.fragmentShader.replace("#include <map_fragment>", `
      vec4 art = mix(texture2D(map, vMapUv), texture2D(uMap2, vMapUv), uMix);
      art.rgb = mix(vec3(1.0), art.rgb, step(vMapUv.y, uReveal));
      float pale = smoothstep(0.75, 1.0, min(art.r, min(art.g, art.b)));
      vec3 rainbow = 0.72 + 0.28 * cos(6.2831 * (vMapUv.x * 1.3 + vMapUv.y * 0.9 + uTime * 0.12 + vec3(0.0, 0.33, 0.67)));
      art.rgb = mix(art.rgb, rainbow, uHolo * (0.25 + 0.75 * pale));
      float streak = abs(fract((vMapUv.x + vMapUv.y * 0.6) * 0.62 - uTime * 0.14) - 0.5);
      art.rgb += uGloss * (0.5 * smoothstep(0.07, 0.05, streak) + 0.35 * smoothstep(0.015, 0.0, abs(streak - 0.11)));
      if (!gl_FrontFacing) art = vec4(uBack, 1.0);
      diffuseColor *= vec4(min(art.rgb, 1.0), art.a);`);
  };
  m.userData.u = u;
  return m;
}

/** See-through decorative film. uKind: 0 rainbow, 1 glitter, 2 stars, 3 cracked glass.
    uTilt shifts the colours, the way they move when you turn a real one. */
export function holoMat() {
  const u = {uKind: {value: 0}, uTilt: {value: 0}};
  const blank = new T.DataTexture(new Uint8Array([255]), 1, 1, T.RedFormat); blank.needsUpdate = true; // gives us vMapUv
  const m = new T.MeshBasicMaterial({map: blank, transparent: true, side: T.DoubleSide, depthWrite: false});
  m.onBeforeCompile = s => {
    Object.assign(s.uniforms, u);
    s.fragmentShader = `uniform float uKind, uTilt;
      vec2 rnd(vec2 p) { return fract(sin(vec2(dot(p, vec2(127.1, 311.7)), dot(p, vec2(269.5, 183.3)))) * 43758.5453); }
      vec3 hue(float h) { return 0.62 + 0.38 * cos(6.2831 * (h + vec3(0.0, 0.33, 0.67))); }
      ` + s.fragmentShader.replace("#include <map_fragment>", `
      vec2 p = vMapUv; vec3 c; float a;
      if (uKind < 0.5) {
        c = hue(p.x * 1.1 + p.y * 0.8 + uTilt); a = 0.42;
      } else if (uKind < 1.5) {
        vec2 g = p * 44.0, r = rnd(floor(g));
        float flake = smoothstep(0.42, 0.3, length(fract(g) - 0.5 - (r - 0.5) * 0.35) / (0.6 + 0.5 * r.y)); // round, scattered
        float flash = pow(0.5 + 0.5 * sin(6.2831 * (r.x + uTilt * 2.0)), 5.0);
        c = mix(hue(r.y + uTilt), vec3(1.0), flash * 0.55); a = 0.12 + flake * (0.22 + 0.66 * flash);
      } else if (uKind < 2.5) {
        vec2 g = p * 8.0; g.x += 0.5 * mod(floor(g.y), 2.0);
        vec2 q = fract(g) - 0.5; float an = atan(q.x, q.y), size = 0.19 + 0.12 * rnd(floor(g)).x;
        float star = smoothstep(0.03, 0.0, length(q) - size * (0.72 + 0.28 * cos(5.0 * an)));
        c = mix(hue(p.x * 0.5 + uTilt), hue(rnd(floor(g)).y + uTilt * 2.0) + 0.1, star); a = 0.16 + 0.6 * star;
      } else {
        vec2 g = p * 6.0, id = vec2(0.0); float d1 = 9.0, d2 = 9.0;
        for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
          vec2 n = floor(g) + vec2(float(x), float(y)); float d = distance(g, n + rnd(n));
          if (d < d1) { d2 = d1; d1 = d; id = n; } else if (d < d2) d2 = d;
        }
        float crack = smoothstep(0.05, 0.02, d2 - d1);
        c = mix(hue(rnd(id).x + uTilt * 1.5 + dot(p, rnd(id) - 0.5)), vec3(1.0), crack); a = mix(0.42, 0.85, crack);
      }
      diffuseColor = vec4(c, a);`);
  };
  m.userData.u = u;
  return m;
}

// ------------------------------------------------------------------------ shapes

export function mesh(geo, mat, {ink = 0.022, shadow = true} = {}) {
  const m = new T.Mesh(geo, mat);
  m.castShadow = m.receiveShadow = shadow;
  if (ink && !mat.transparent) m.add(new T.Mesh(geo, inkMat(ink))); // it would show through glass
  return m;
}
export function at(o, x = 0, y = 0, z = 0) { o.position.set(x, y, z); return o; }
export function group(...kids) { const g = new T.Group(); if (kids.length) g.add(...kids); return g; }

/** Rounded box with continuous normals, so the ink outline has no gaps at the corners. */
export function rbox(w, h, d, r, color, o = {}) {
  const n = 7, g = new T.BoxGeometry(1, 1, 1, n, n, n), p = g.attributes.position, q = g.attributes.normal;
  const v = new T.Vector3(), half = [w / 2, h / 2, d / 2];
  r = Math.min(r, ...half);
  for (let i = 0; i < p.count; i++) {
    const c = [p.getX(i), p.getY(i), p.getZ(i)];
    // The middle slice stretches to the straight part; the others wrap round the corner.
    v.fromArray(c.map(x => Math.sign(x) * Math.max(0, Math.abs(x) - 0.5 / n) / (0.5 - 0.5 / n))).normalize();
    q.setXYZ(i, v.x, v.y, v.z);
    p.setXYZ(i, ...c.map((x, k) => Math.sign(x) * (half[k] - r) + v.getComponent(k) * r));
  }
  return mesh(g, color.isMaterial ? color : toon(color), o);
}

/** Cylinder with soft rims; `axis` "x", "y" or "z". */
export function cyl(r, h, color, {axis = "y", rim = Math.min(r, h) * 0.18, ...o} = {}) {
  const pts = [new T.Vector2(0.0001, -h / 2)];
  for (let i = 0; i <= 4; i++) { const a = -Math.PI / 2 + i * Math.PI / 8; pts.push(new T.Vector2(r - rim + Math.cos(a) * rim, -h / 2 + rim + Math.sin(a) * rim)); }
  for (let i = 0; i <= 4; i++) { const a = i * Math.PI / 8; pts.push(new T.Vector2(r - rim + Math.cos(a) * rim, h / 2 - rim + Math.sin(a) * rim)); }
  pts.push(new T.Vector2(0.0001, h / 2));
  const g = new T.LatheGeometry(pts, 36);
  if (axis === "x") g.rotateZ(Math.PI / 2);
  if (axis === "z") g.rotateX(Math.PI / 2);
  return mesh(g, color.isMaterial ? color : toon(color), o);
}
export const ball = (r, color, o) => mesh(new T.SphereGeometry(r, 24, 16), color.isMaterial ? color : toon(color), o);

/** Plain slab with ruled edges, for cutaway drawings. */
export function slab(w, h, d, color, o = {}) {
  const g = new T.BoxGeometry(w, h, d), m = mesh(g, color.isMaterial ? color : toon(color), {ink: 0, ...o});
  m.add(new T.LineSegments(new T.EdgesGeometry(g), new T.LineBasicMaterial({color: C.ink})));
  return m;
}

/** Flat line of width `w` through [x, y] points in the xy plane; draw(k) shows the first k (0-1). */
export function ribbon(pts, w, color) {
  const n = pts.length, pos = new Float32Array(n * 6), idx = [];
  for (let i = 0; i < n; i++) {
    const a = pts[i && !pts[i].jump ? i - 1 : i], b = pts[i < n - 1 && !pts[i + 1].jump ? i + 1 : i];
    const dx = b[0] - a[0], dy = b[1] - a[1], l = Math.hypot(dx, dy) || 1, nx = -dy / l * w / 2, ny = dx / l * w / 2;
    pos.set([pts[i][0] + nx, pts[i][1] + ny, 0, pts[i][0] - nx, pts[i][1] - ny, 0], i * 6);
    if (i && !pts[i].jump) idx.push(i * 2 - 2, i * 2 - 1, i * 2, i * 2, i * 2 - 1, i * 2 + 1);
  }
  const g = new T.BufferGeometry();
  g.setAttribute("position", new T.BufferAttribute(pos, 3));
  g.setIndex(idx);
  const m = new T.Mesh(g, flat(color, {side: T.DoubleSide}));
  m.frustumCulled = false;
  m.draw = k => g.setDrawRange(0, Math.floor(clamp(k) * idx.length / 6) * 6);
  return m;
}

// --------------------------------------------------------------- paper that bends

/** Paper fed along a path. place(lead, path): the leading edge sits at distance `lead`;
    path(s) returns [y, z]. The picture's bottom edge leads. */
export function strip(w, len, mat, {n = 70, shadow = true, edge = false} = {}) {
  const g = new T.PlaneGeometry(w, len, 1, n), m = mesh(g, mat, {ink: 0, shadow}), p = g.attributes.position;
  m.frustumCulled = false;
  if (edge) { // ruled outline that bends along
    const idx = [0, 1, n * 2, n * 2 + 1], line = new T.BufferGeometry();
    for (let j = 0; j < n; j++) idx.push(j * 2, j * 2 + 2, j * 2 + 1, j * 2 + 3);
    line.setAttribute("position", p); line.setIndex(idx);
    const l = new T.LineSegments(line, new T.LineBasicMaterial({color: C.ink})); l.frustumCulled = false; m.add(l);
  }
  m.place = (lead, path) => {
    for (let j = 0; j <= n; j++) {
      const [y, z] = path(lead - (1 - j / n) * len);
      for (let i = 0; i < 2; i++) { p.setY(j * 2 + i, y); p.setZ(j * 2 + i, z); }
    }
    p.needsUpdate = true;
    g.computeVertexNormals();
  };
  return m;
}

/** A flat sheet lying in its own xy plane. curl(angle, d0, r) rolls up everything further than
    `d0` from the centre in the direction `angle`, like peeling a sticker. */
export function leaf(w, h, mat, {n = 32, shadow = true} = {}) {
  const g = new T.PlaneGeometry(w, h, n, n), m = mesh(g, mat, {ink: 0, shadow}), p = g.attributes.position, base = p.array.slice();
  m.frustumCulled = false;
  m.curl = (angle, d0, r, max = Math.PI * 0.92) => {
    const dx = Math.cos(angle), dy = Math.sin(angle);
    for (let i = 0; i < p.count; i++) {
      const x = base[i * 3], y = base[i * 3 + 1], d = x * dx + y * dy - d0;
      if (d <= 0) { p.setXYZ(i, x, y, 0); continue; }
      const a = Math.min(d / r, max), rest = d - a * r;
      const along = Math.sin(a) * r + Math.cos(a) * rest - d;
      p.setXYZ(i, x + along * dx, y + along * dy, (1 - Math.cos(a)) * r + Math.sin(a) * rest);
    }
    p.needsUpdate = true;
    g.computeVertexNormals();
  };
  return m;
}
/** Lay a leaf (or sticker) flat, face up. */
export function lay(m) { m.rotation.x = -Math.PI / 2; return m; }

// ------------------------------------------------------------------- sticker art

// Each design is an outline around (0, 0) about 1 unit in radius (y down, like a canvas) and a
// function that paints it. The outline drives the picture, the cut line and the blade's path.
const polar = (f, n = 120) => Array.from({length: n}, (_, i) => { const a = i / n * Math.PI * 2, r = f(a); return [Math.cos(a) * r, Math.sin(a) * r]; });
const union = circles => polar(a => Math.max(...circles.map(([x, y, r]) => {
  const b = x * Math.cos(a) + y * Math.sin(a), d = b * b - (x * x + y * y - r * r);
  return d < 0 ? 0 : b + Math.sqrt(d);
})));
const hex = n => "#" + n.toString(16).padStart(6, "0");

const OUTLINES = {
  star: polar(a => { const k = Math.abs(((a + Math.PI / 2) / (Math.PI * 2 / 5) % 1 + 1) % 1 - 0.5) * 2; return 0.62 + 0.4 * k ** 1.5; }),
  cat: polar(a => { const ear = c => Math.max(0, 1 - Math.abs(Math.atan2(Math.sin(a - c), Math.cos(a - c))) / 0.36); return 0.8 + 0.34 * (ear(-0.85) + ear(-Math.PI + 0.85)); }),
  flower: polar(a => 0.84 + 0.15 * Math.cos(6 * a)),
  heart: Array.from({length: 120}, (_, i) => { const a = i / 120 * Math.PI * 2; return [0.92 * Math.sin(a) ** 3, -(13 * Math.cos(a) - 5 * Math.cos(2 * a) - 2 * Math.cos(3 * a) - Math.cos(4 * a)) / 17 - 0.05]; }),
  cloud: union([[0, 0.1, 0.5], [-0.5, 0.2, 0.42], [0.5, 0.2, 0.42], [-0.18, -0.2, 0.5], [0.28, -0.12, 0.44]]),
  shroom: [...Array.from({length: 41}, (_, i) => { const a = Math.PI + i / 40 * Math.PI; return [Math.cos(a) * 0.95, Math.sin(a) * 0.9 + 0.12]; }), [0.86, 0.28], [0.4, 0.3], [0.44, 0.78], [0.3, 0.92], [-0.3, 0.92], [-0.44, 0.78], [-0.4, 0.3], [-0.86, 0.28]],
  house: [[0, -0.95], [0.95, -0.1], [0.72, 0], [0.72, 0.85], [-0.72, 0.85], [-0.72, 0], [-0.95, -0.1]],
};
export const DESIGNS = Object.keys(OUTLINES);
const FILL = {star: C.sun, cat: C.orange, flower: C.pink, heart: C.tomato, cloud: C.sky, shroom: C.cream, house: C.cream};

function trace(ctx, pts) { ctx.beginPath(); pts.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)); ctx.closePath(); }
function paintFace(ctx, y, s = 1) {
  ctx.fillStyle = hex(C.ink);
  for (const x of [-0.24, 0.24]) { ctx.beginPath(); ctx.ellipse(x * s, y, 0.075 * s, 0.1 * s, 0, 0, 7); ctx.fill(); }
  ctx.fillStyle = "#fff";
  for (const x of [-0.215, 0.265]) { ctx.beginPath(); ctx.arc(x * s, y - 0.035 * s, 0.028 * s, 0, 7); ctx.fill(); }
  ctx.fillStyle = "rgb(232 85 62 / 0.45)";
  for (const x of [-0.41, 0.41]) { ctx.beginPath(); ctx.ellipse(x * s, y + 0.12 * s, 0.09 * s, 0.055 * s, 0, 0, 7); ctx.fill(); }
  ctx.strokeStyle = hex(C.ink); ctx.lineWidth = 0.045 * s; ctx.lineCap = "round";
  ctx.beginPath(); ctx.arc(0, y + 0.06 * s, 0.09 * s, 0.35, Math.PI - 0.35); ctx.stroke();
}
export const WHITE = 0.15, LINE = 0.045; // white border and cut line, in sticker radii

/** Draw a design at the canvas origin. `cut` adds the black cut line, `art: false` leaves a hole. */
export function paintSticker(ctx, name, {cut = false, art = true, white = WHITE, line = LINE} = {}) {
  const pts = OUTLINES[name];
  ctx.lineJoin = "round";
  const ring = (w, c) => { trace(ctx, pts); ctx.lineWidth = w * 2; ctx.strokeStyle = ctx.fillStyle = c; ctx.stroke(); ctx.fill(); };
  if (cut) ring(white + line, "#111");
  if (!art) { ring(white, "#e9d9bb"); return; }
  if (white) ring(white, "#fff");
  ctx.save();
  trace(ctx, pts); ctx.fillStyle = hex(FILL[name]); ctx.fill(); ctx.clip();
  const dot = (x, y, r, c) => { ctx.fillStyle = hex(c); ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fill(); };
  if (name === "shroom") {
    ctx.fillStyle = hex(C.tomato); ctx.fillRect(-1, -1, 2, 1.3);
    dot(-0.45, -0.2, 0.17, C.white); dot(0.1, -0.5, 0.18, C.white); dot(0.55, -0.1, 0.15, C.white);
  } else if (name === "house") {
    ctx.fillStyle = hex(C.tomato); trace(ctx, [[0, -1], [1, -0.05], [-1, -0.05]]); ctx.fill();
  } else if (name === "flower") dot(0, 0, 0.55, C.sun);
  else if (name === "cat") {
    ctx.fillStyle = hex(C.pink);
    for (const s of [-1, 1]) { trace(ctx, [[s * 0.72, -0.82], [s * 0.36, -0.7], [s * 0.72, -0.42]]); ctx.fill(); }
    ctx.fillStyle = hex(C.tomato); for (const x of [-0.16, 0, 0.16]) ctx.fillRect(x - 0.035, -0.85, 0.07, 0.3);
  }
  ctx.restore();
  trace(ctx, pts); ctx.lineWidth = 0.06; ctx.strokeStyle = hex(C.ink); ctx.stroke();
  paintFace(ctx, {shroom: 0.52, house: 0.32, heart: -0.1, star: 0.02, cloud: 0.12}[name] ?? 0.05, name === "shroom" ? 0.8 : 1.05);
}

/** The outline grown by `off`: where the cut line is. */
const offsets = new Map();
export function cutPath(name, off = WHITE + LINE / 2) {
  const key = name + off;
  if (!offsets.has(key)) {
    const P = OUTLINES[name];
    const dist = (x, y) => {
      let best = 9;
      for (let i = 0; i < P.length; i++) {
        const [ax, ay] = P[i], [bx, by] = P[(i + 1) % P.length], dx = bx - ax, dy = by - ay;
        const t = clamp(((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1));
        best = Math.min(best, Math.hypot(x - ax - t * dx, y - ay - t * dy));
      }
      return best;
    };
    offsets.set(key, polar(a => { // walk in from outside until the outline is `off` away
      let r = 1.9;
      for (let i = 0; i < 60; i++) { const d = dist(Math.cos(a) * r, Math.sin(a) * r) - off; if (d < 0.002) break; r -= d; }
      return r;
    }, 100));
  }
  return offsets.get(key);
}

export function canvasTex(w, h, draw) {
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  const ctx = c.getContext("2d");
  draw(ctx, w, h);
  const t = new T.CanvasTexture(c);
  t.colorSpace = T.SRGBColorSpace; t.anisotropy = 8;
  t.redraw = f => { ctx.setTransform(1, 0, 0, 1, 0, 0); f(ctx, w, h); t.needsUpdate = true; };
  return t;
}
const texCache = new Map();
const cached = (key, make) => { if (!texCache.has(key)) texCache.set(key, make()); return texCache.get(key); };

/** One cut-out sticker, `r` in units, standing in the xy plane. */
export function sticker(name, r) {
  const span = 1.4, pts = cutPath(name, WHITE);
  const map = cached("s-" + name, () => canvasTex(512, 512, ctx => {
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, 512, 512);
    ctx.translate(256, 256); ctx.scale(256 / span, 256 / span); paintSticker(ctx, name);
  }));
  const g = new T.ShapeGeometry(new T.Shape(pts.map(([x, y]) => new T.Vector2(x * r, -y * r))));
  const p = g.attributes.position, uv = g.attributes.uv;
  for (let i = 0; i < p.count; i++) uv.setXY(i, p.getX(i) / r / span / 2 + 0.5, p.getY(i) / r / span / 2 + 0.5);
  const m = mesh(g, sheetMat(map), {ink: 0});
  // A thin dark rim behind it, so a white border still reads on a pale background.
  const rim = new T.Mesh(new T.ShapeGeometry(new T.Shape(cutPath(name, WHITE + 0.045).map(([x, y]) => new T.Vector2(x * r, -y * r)))), flat(C.ink, {side: T.DoubleSide}));
  rim.position.z = -0.012;
  m.add(rim);
  m.rim = rim;
  return m;
}

// The A4 sheet every scene shares: 12 stickers, positions in mm.
const rand = rng(11);
export const LAYOUT = Array.from({length: 12}, (_, i) => ({
  name: DESIGNS[(i * 3 + (i > 6 ? 1 : 0)) % 7], x: 41 + (i % 3) * 64, y: 45 + Math.floor(i / 3) * 69, s: 23.5, rot: (rand() - 0.5) * 1.1,
}));
/** kind: "print" (art + cut lines), "holes" (stickers taken off), "blank". */
export const sheetTex = kind => cached("sheet-" + kind, () => canvasTex(1050, 1485, (ctx, w, h) => {
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, w, h);
  if (kind === "blank") return;
  for (const {name, x, y, s, rot} of LAYOUT) {
    ctx.setTransform(5, 0, 0, 5, x * 5, y * 5);
    ctx.rotate(rot); ctx.scale(s, s); paintSticker(ctx, name, {cut: true, art: kind === "print"});
  }
}));
/** A square card with one big sticker on it. `mutate(ctx, w)` can ruin the result. */
export const cardTex = (name, {paper = "#fff", cut = true, r = 0.72, mutate, key = ""} = {}) =>
  cached(["card", name, paper, cut, r, key].join(), () => canvasTex(700, 700, (ctx, w) => {
    if (paper) { ctx.fillStyle = paper; ctx.fillRect(0, 0, w, w); }
    ctx.translate(w / 2, w / 2); ctx.scale(w / 2 * r, w / 2 * r); paintSticker(ctx, name, {cut, white: paper ? WHITE : 0});
    if (mutate) { ctx.setTransform(1, 0, 0, 1, 0, 0); mutate(ctx, w); }
  }));
/** A sheet sticker's place on an A4 leaf centred at the origin (xy plane, units). */
export const onSheet = l => [(l.x - 105) / 100, (148.5 - l.y) / 100];
/** Every cut path on the sheet as one tool path, in leaf coordinates. */
export function sheetPath() {
  const out = [];
  for (const l of LAYOUT) {
    const [cx, cy] = onSheet(l), pts = cutPath(l.name), c = Math.cos(l.rot), s = Math.sin(l.rot), k = l.s / 100;
    [...pts, pts[0]].forEach(([x, y], i) => {
      const q = [cx + (x * c - y * s) * k, cy - (x * s + y * c) * k];
      if (!i) q.jump = true; // travel with the blade up
      out.push(q);
    });
  }
  return out;
}

// ------------------------------------------------------------------------ faces

/** Eyes, cheeks and a mouth. tick(t, look) blinks and follows the pointer. */
export function face(s = 1, {mouth = true, phase = 0} = {}) {
  const g = group(), eyes = [];
  for (const x of [-0.24, 0.24]) {
    const e = group();
    const b = ball(0.095 * s, flat(C.ink), {ink: 0, shadow: false}); b.scale.set(1, 1.25, 0.35);
    const w = ball(0.032 * s, flat(C.white), {ink: 0, shadow: false}); at(w, 0.03 * s, 0.045 * s, 0.03 * s); w.scale.z = 0.4;
    e.add(b, w); at(e, x * s, 0, 0); eyes.push(e); g.add(e);
    const c = ball(0.075 * s, flat(0xf59a86), {ink: 0, shadow: false}); c.scale.set(1.2, 0.7, 0.15);
    g.add(at(c, x * 1.85 * s, -0.12 * s, 0));
  }
  if (mouth) {
    const m = new T.Mesh(new T.TorusGeometry(0.075 * s, 0.02 * s, 8, 16, Math.PI), flat(C.ink));
    m.rotation.z = Math.PI; g.add(at(m, 0, -0.06 * s, 0.01));
  }
  g.tick = (t, look) => {
    const k = (t + phase) % 3.7, shut = k < 0.16 ? 1 - Math.sin(k / 0.16 * Math.PI) * 0.9 : 1;
    for (const [i, e] of eyes.entries()) {
      e.scale.y = shut;
      e.position.x = (i ? 0.24 : -0.24) * s + look.x * 0.05 * s;
      e.position.y = look.y * 0.045 * s;
    }
  };
  return g;
}

// --------------------------------------------------------------------- machines

export function printer() {
  const g = group();
  const body = at(rbox(3.3, 1.15, 2.2, 0.24, C.cream), 0, 0.75, 0);
  const lid = at(rbox(2.9, 0.18, 1.35, 0.09, C.teal), 0, 1.38, 0.2);
  const slot = at(rbox(2.4, 0.22, 0.1, 0.05, C.ink, {ink: 0}), 0, 0.5, 1.09);
  const tray = at(rbox(2.5, 0.09, 1.1, 0.045, C.grey), 0, 0.2, 1.45);
  const rear = at(rbox(2.5, 1.7, 0.1, 0.05, C.grey), 0, 2.0, -1.26); rear.rotation.x = -0.35;
  const eyes = at(face(1.15, {mouth: false}), 0, 0.98, 1.11);
  g.add(body, lid, slot, tray, rear, eyes);
  [C.tomato, C.sun].forEach((c, i) => g.add(at(cyl(0.075, 0.06, c, {axis: "z", ink: 0.015}), 1.2 + i * 0.2, 1.05, 1.11)));
  for (const x of [-1.3, 1.3]) for (const z of [-0.8, 0.8]) g.add(at(cyl(0.14, 0.2, C.dark), x, 0.1, z));
  g.face = eyes;
  /** Paper path: down the rear tray, through the body, out of the mouth (s = 0). */
  g.path = s => {
    if (s > 0) return [lerp(0.5, 0.07, seg(s, 0, 2.2)), 1.1 + s];
    if (s > -1.7) return [0.5, 1.1 + s];
    return [0.5 - (s + 1.7) * 0.94, -0.6 + (s + 1.7) * 0.343];
  };
  g.START = -1.75; g.END = 3.05;
  return g;
}

/** The little cold laminator from guide1.png: two silicone rollers in a steel frame. */
export function applicator() {
  const g = group(), rolls = [];
  g.add(at(rbox(3.0, 0.07, 0.84, 0.03, C.steel), 0, 0.12, 0));
  for (const z of [-0.42, 0.42]) g.add(at(rbox(3.0, 0.2, 0.06, 0.03, C.steel), 0, 0.17, z));
  for (const x of [-1.52, 1.52]) {
    g.add(at(rbox(0.09, 0.9, 0.92, 0.045, C.grey), x, 0.5, 0));
    for (const z of [-0.27, 0.27]) {
      const bx = x * 0.945;
      g.add(at(cyl(0.035, 0.85, C.sun, {ink: 0.012}), bx, 0.55, z));
      for (let i = 0; i < 4; i++) {
        const r = new T.Mesh(new T.TorusGeometry(0.06, 0.016, 8, 18), toon(0xd9a441)); r.rotation.x = Math.PI / 2;
        g.add(at(r, bx, 0.78 + i * 0.045, z));
      }
    }
    for (const z of [-0.3, 0.3]) g.add(at(cyl(0.09, 0.09, C.dark), x * 0.92, 0.045, z));
  }
  for (const y of [0.35, 0.69]) {
    const r = at(cyl(0.17, 2.72, C.orange, {axis: "x", rim: 0.03}), 0, y, 0);
    for (let i = 0; i < 3; i++) { // stripes, so you can see it turn
      const a = i * Math.PI * 2 / 3, b = mesh(new T.BoxGeometry(2.6, 0.012, 0.03), flat(0xf79468), {ink: 0, shadow: false});
      b.rotation.x = -a; r.add(at(b, 0, Math.cos(a) * 0.168, -Math.sin(a) * 0.168));
    }
    rolls.push(r); g.add(r);
  }
  const lobes = new T.Shape(polar(a => 0.27 + 0.035 * Math.cos(7 * a), 84).map(([x, y]) => new T.Vector2(x, y)));
  const kg = new T.ExtrudeGeometry(lobes, {depth: 0.14, bevelEnabled: true, bevelSize: 0.03, bevelThickness: 0.03, bevelSegments: 3});
  kg.rotateY(-Math.PI / 2);
  const knob = at(mesh(kg, toon(C.dark), {ink: 0}), -1.66, 0.35, 0);
  const dot = at(cyl(0.05, 0.05, C.sun, {axis: "x", ink: 0}), -0.17, 0.17, 0); knob.add(dot);
  g.add(knob);
  g.face = at(face(0.55, {mouth: true}), 0, 0.185, 0.46); g.add(g.face);
  g.turn = a => { rolls[0].rotation.x = -a; rolls[1].rotation.x = a; knob.rotation.x = -a; };
  g.NIP = 0.52;
  return g;
}

/** Scan-to-cut machine. The mat slides in z, the carriage in x; go(x, y) puts the blade over
    that point of the sheet, the way the real one does it. */
export function cutter() {
  const g = group();
  g.add(at(rbox(4.3, 0.24, 1.7, 0.1, C.cream), 0, 0.12, 0));
  for (const x of [-1.9, 1.9]) g.add(at(rbox(0.62, 1.3, 1.7, 0.2, C.cream), x, 0.66, 0));
  g.add(at(rbox(3.5, 0.46, 0.62, 0.14, C.teal), 0, 1.16, -0.05));
  g.add(at(rbox(3.3, 0.07, 0.08, 0.03, C.grey, {ink: 0.012}), 0, 0.86, 0.26));
  const screen = at(rbox(0.42, 0.05, 0.62, 0.03, C.sky), 1.9, 1.32, 0.3); g.add(screen);
  const car = group();
  car.add(at(rbox(0.72, 0.62, 0.36, 0.12, C.tomato), 0, 1.03, 0));
  const tool = group(at(cyl(0.1, 0.34, C.steel), 0, 0.6, 0));
  const tip = mesh(new T.ConeGeometry(0.045, 0.16, 12), toon(C.dark), {ink: 0}); tip.rotation.x = Math.PI;
  tool.add(at(tip, 0, 0.37, 0)); car.add(tool);
  g.face = at(face(0.72), 0, 1.07, 0.19); car.add(g.face);
  at(car, 0, 0, 0.47); g.add(car);
  const mat = group(at(rbox(2.75, 0.05, 3.5, 0.025, C.mint), 0, 0.265, 0));
  for (let i = -6; i <= 6; i++) mat.add(at(mesh(new T.BoxGeometry(0.008, 0.002, 3.3), flat(0x6fbcae), {ink: 0, shadow: false}), i * 0.2, 0.292, 0));
  const sheet = lay(leaf(2.1, 2.97, sheetMat(sheetTex("print"), {map2: sheetTex("holes")}), {n: 1})); sheet.position.y = 0.298;
  mat.add(sheet); g.add(mat);
  const beam = at(mesh(new T.BoxGeometry(2.7, 0.012, 0.1), flat(0x7dffb0, {transparent: true, opacity: 0.85}), {ink: 0, shadow: false}), 0, 0.31, 0.47); g.add(beam);
  Object.assign(g, {car, mat, sheet, tool, beam});
  g.go = (x, y) => { car.position.x = x; mat.position.z = 0.47 + y; };
  g.blade = up => { tool.position.y = up ? 0.09 : 0; };
  return g;
}

export function scissors() {
  const g = group(), arms = [];
  for (const s of [1, -1]) {
    const a = group();
    const blade = new T.Shape([[-0.1, -0.09], [1.25, -0.01], [1.25, 0.02], [0.2, 0.12], [-0.1, 0.09]].map(([x, y]) => new T.Vector2(x, y * s)));
    a.add(at(mesh(new T.ExtrudeGeometry(blade, {depth: 0.05, bevelEnabled: false}), toon(C.steel), {ink: 0}), 0, 0, s * 0.03 - 0.025));
    const edge = new T.LineSegments(new T.EdgesGeometry(a.children[0].geometry), new T.LineBasicMaterial({color: C.ink}));
    a.children[0].add(edge);
    const arm = at(rbox(0.7, 0.13, 0.1, 0.05, C.tomato), -0.4, -s * 0.13, 0); arm.rotation.z = s * 0.35;
    const loop = mesh(new T.TorusGeometry(0.24, 0.065, 12, 28), toon(C.tomato)); loop.scale.set(1.25, 1, 1);
    a.add(arm, at(loop, -0.98, -s * 0.3, 0)); arms.push(a); g.add(a);
  }
  g.add(cyl(0.06, 0.18, C.sun, {axis: "z", ink: 0.012}));
  g.open = a => { arms[0].rotation.z = a; arms[1].rotation.z = -a; };
  return g;
}

export function sunny(r = 0.6) {
  const g = group(ball(r, flat(C.sun), {shadow: false})), rays = group();
  for (let i = 0; i < 10; i++) {
    const a = i * Math.PI / 5, b = rbox(r * 0.45, r * 0.16, r * 0.16, r * 0.08, flat(C.sun), {shadow: false});
    b.rotation.z = a; rays.add(at(b, Math.cos(a) * r * 1.5, Math.sin(a) * r * 1.5, 0));
  }
  const f = at(face(r * 1.3), 0, 0, r * 0.97);
  g.add(rays, f);
  g.tick = (t, look) => { rays.rotation.z = t * 0.5; f.tick(t, look); };
  return g;
}

/** Domes of water or air, `spots` = [x, y, z, r]. size(i, k) scales one. */
export function domes(spots, mat, ink = 0) {
  const g = group();
  const geo = new T.SphereGeometry(1, 20, 10, 0, Math.PI * 2, 0, Math.PI / 2);
  for (const [x, y, z] of spots) {
    const d = mesh(geo, mat, {ink, shadow: false});
    if (ink) { const w = ball(0.17, flat(C.white), {ink: 0, shadow: false}); w.scale.set(1.3, 0.5, 0.8); d.add(at(w, -0.35, 0.84, 0.2)); }
    g.add(at(d, x, y, z));
  }
  g.size = (i, k, flatness = 0.55) => { const r = Math.max(0.0001, spots[i][3] * k); g.children[i].scale.set(r, r * flatness, r); g.children[i].visible = k > 0.01; };
  spots.forEach((_, i) => g.size(i, 0));
  return g;
}

// ------------------------------------------------------------------------ scenes

/** A lit, empty scene. `view`: at (look-at point), fit [w, h] that must stay visible, az/el in radians. */
export function stage(view, {ground = 0} = {}) {
  const scene = new T.Scene();
  scene.add(new T.HemisphereLight(0xffffff, 0xe6dccb, 1.75));
  const sun = new T.DirectionalLight(0xffffff, 1.9);
  sun.position.set(-4, 10, 6.5); sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024); sun.shadow.bias = -0.0008; sun.shadow.normalBias = 0.02;
  const span = Math.max(...view.fit) * 1.05;
  Object.assign(sun.shadow.camera, {left: -span, right: span, top: span, bottom: -span, near: 0.5, far: 40});
  scene.add(sun);
  if (ground !== null) {
    const f = lay(new T.Mesh(new T.PlaneGeometry(60, 60), new T.ShadowMaterial({color: C.ink, opacity: 0.2})));
    f.position.y = ground; f.receiveShadow = true; scene.add(f);
  }
  const S = {scene, view: {az: 0.5, el: 0.5, ...view}, labels: [], state: {}, faces: [], poster: 3, loop: 8};
  /** Text pinned to a point (a Vector3-like array or an Object3D plus offset). */
  S.label = (text, target, {off = [0, 0, 0], when, href, name} = {}) => { S.labels.push({text, target, off: new T.Vector3(...off), when, href, name}); };
  return S;
}
